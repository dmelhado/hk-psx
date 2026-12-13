#!/usr/bin/env python3
"""Compare two Hollow Knight installs' Unity data object by object.

Shows whether a native Linux build (the hkref oracle) carries the same game
content as the Windows build the cookers read. Every file under the two
`*_Data` folders is compared:

- byte-identical files pass outright;
- Unity serialized files (levelN, *.assets, globalgamemanagers, the built-in
  extra resources) are loaded with UnityPy and compared object by object. Objects
  are paired on path_id, except MonoScripts (paired by assembly, namespace and
  class), MonoBehaviours (by GameObject, script and position among that script's
  components) and anything left unpaired (by class and name), because a platform
  build may number those differently. A pair must have the same raw bytes or,
  read field by field, the same values, with PPtrs compared by what they name;
- a differing `.resS` / `.resource` stream file is checked object by object too:
  every non-texture, non-video object streaming from it (meshes, audio clips)
  must stream byte-identical data;
- any other differing file is reported, and so is any file present in only one
  copy.

Each difference lands in one of three tiers (see TIERS): `identical` content
that is only numbered differently; `expected` platform differences (the m_Script
PPtr, textures and shaders compiled for another GPU or API, the preload list,
player settings, platform-only scripts, video encodings, platform config files);
and `unexplained`, which is everything else. Exit status 1 when `unexplained`
is not empty.

Managed code, the Mono runtime and native plugins are listed but not compared
(the assemblies need IL-level comparison with MethodSpec tokens resolved).

Writes .hkpsx/source-compare.json (ignored; names, ids and field paths only).

  .venv/bin/python -I tools/compare_sources.py ~/hk-source/windows ~/hk-source/linux
"""

import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

# Unity class ids.
MESH, TEXTURE_2D, SHADER, AUDIO_CLIP, CUBEMAP = 43, 28, 48, 83, 89
MONO_BEHAVIOUR, MONO_SCRIPT, TEXTURE_3D, PRELOAD_DATA = 114, 115, 117, 150
TEXTURE_2D_ARRAY, CUBEMAP_ARRAY, VIDEO_CLIP = 187, 188, 329
# Classes whose payload may live in a .resS / .resource stream file.
STREAMING = {MESH, TEXTURE_2D, AUDIO_CLIP, CUBEMAP, TEXTURE_3D, TEXTURE_2D_ARRAY, CUBEMAP_ARRAY, VIDEO_CLIP}
# Their payload is encoded for the platform (GPU texture formats, video codecs).
PLATFORM_PAYLOAD = {TEXTURE_2D, CUBEMAP, TEXTURE_3D, TEXTURE_2D_ARRAY, CUBEMAP_ARRAY, VIDEO_CLIP}

# Sprite-atlas page textures carry their format and a content hash in their names
# (sactx-PAGE-WxH-FORMAT-ATLAS-HASH); a platform build may number them differently.
ATLAS_PAGE = re.compile(r'sactx-(\d+)-(\d+x\d+)-(.+)-(.+)-([0-9a-f]{8})')
# Player-wide settings a platform build fills in for itself.
PLATFORM_SETTINGS = {'PlayerSettings', 'GraphicsSettings', 'MonoManager', 'BuildSettings',
                     'ResourceManager', 'QualitySettings', 'InputManager'}
# Assemblies that exist only for one platform's services (Xbox GDK). Assembly-CSharp's
# platform-only classes are named in PLATFORM_CLASSES.
PLATFORM_ASSEMBLIES = {'XGamingRuntime', 'SharpDX', 'SharpDX.DirectInput'}
PLATFORM_CLASSES = {('Assembly-CSharp', '', 'GOGGalaxyOnlineSubsystem')}
# Small non-serialized files a platform build writes for itself.
PLATFORM_FILES = {'boot.config', 'ScriptingAssemblies.json', 'StreamingAssets/BuildMetadata.json'}
NOT_COMPARED = ('Managed/', 'MonoBleedingEdge/', 'Plugins/', 'Resources/UnityPlayer.png')
TIERS = ('identical', 'expected', 'unexplained')


def data_dir(install):
    install = Path(install).expanduser().resolve()
    if (install / 'globalgamemanagers').is_file():
        return install
    found = [p for p in install.glob('*_Data') if (p / 'globalgamemanagers').is_file()]
    if len(found) != 1:
        raise SystemExit(f'{install}: expected one *_Data folder with globalgamemanagers')
    return found[0]


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def is_serialized(name):
    base = name.rsplit('/', 1)[-1]
    return (base.startswith('level') and base[5:].isdigit()) or base.endswith('.assets') \
        or base in ('globalgamemanagers', 'unity_builtin_extra', 'unity default resources')


def stream_owner(name):
    """The serialized file a .resS / .resource stream belongs to."""
    if name.endswith('.resS'):
        return name[:-len('.resS')]
    if name.endswith('.resource'):
        stem = name[:-len('.resource')]
        return stem if stem.endswith('.assets') else stem + '.assets'
    return None


class Copy:
    """One install's serialized files, loaded lazily and resolved like the engine does."""

    def __init__(self, directory):
        import UnityPy
        from UnityPy.helpers import TypeTreeHelper
        TypeTreeHelper.read_typetree_boost = None  # the C reader misreads generated trees (host/source.py)
        self.directory = Path(directory)
        self.env = UnityPy.Environment()
        self.env.path = str(self.directory)
        self.files = {}
        self.scripts = {}
        self.components = {}
        self.generator = None

    def file(self, name):
        name = name.replace('\\', '/')
        base = name.rsplit('/', 1)[-1]
        # Externals name the data folder's files by bare name and the built-in
        # libraries by an editor path ("library/unity default resources").
        if base not in self.files:
            path = next((p for p in (self.directory / base, self.directory / 'Resources' / base)
                         if p.is_file()), None)
            self.files[base] = self.env.load_file(str(path)) if path else None
        return self.files[base]

    def use_generator(self, managed):
        """MonoBehaviour field layouts, from one Managed folder (the cook input's)."""
        if self.generator is None:
            from source import Generator
            self.generator = Generator('6000.0.61f1')
            self.generator.load_local_dll_folder(str(managed))
            self.env.typetree_generator = self.generator

    def script(self, owner, file_id, path_id):
        """(assembly, namespace, class) of the MonoScript a PPtr in `owner` names."""
        key = (owner.name, file_id, path_id)
        if key not in self.scripts:
            target = owner if file_id == 0 else self.file(owner.externals[file_id - 1].path)
            if target is None or path_id not in target.objects:
                self.scripts[key] = ('<unresolved>', str(file_id), str(path_id))
            else:
                self.scripts[key] = script_key(target.objects[path_id])
        return self.scripts[key]

    def component_keys(self, file):
        """Each MonoBehaviour's (GameObject path_id, script, position among that script's
        components on the GameObject): what it is, whatever path_id the build gave it."""
        if file.name not in self.components:
            groups = defaultdict(list)
            for pid, obj in file.objects.items():
                if obj.class_id == MONO_BEHAVIOUR:
                    raw = obj.get_raw_data()
                    go = int.from_bytes(raw[4:12], 'little', signed=True)
                    groups[(go, self.script(file, *pptr(raw)))].append(pid)
            by_pid = {}
            for (go, script), pids in groups.items():
                if len(pids) > 1:
                    # Several of one script on one GameObject: their order in m_Component.
                    order = [c['component']['m_PathID'] for c in file.objects[go].read_typetree()['m_Component']] \
                        if go in file.objects else []
                    pids.sort(key=lambda p: order.index(p) if p in order else len(order) + p)
                for nth, pid in enumerate(pids):
                    by_pid[pid] = ('component', go, script, nth)
            self.components[file.name] = by_pid
        return self.components[file.name]

    def identity(self, owner, ref):
        """What a PPtr names, in terms that do not depend on the build's numbering."""
        file_id, path_id = ref['m_FileID'], ref['m_PathID']
        if path_id == 0:
            return None
        if file_id < 0 or file_id > len(owner.externals):
            return ('<bad file id>', file_id, path_id)
        base = (owner.name if file_id == 0 else owner.externals[file_id - 1].path).replace('\\', '/').rsplit('/', 1)[-1]
        target = owner if file_id == 0 else self.file(owner.externals[file_id - 1].path)
        if target is None or path_id not in target.objects:
            return (base, '<unresolved>', path_id)
        obj = target.objects[path_id]
        if obj.class_id == MONO_BEHAVIOUR:
            return (base,) + self.component_keys(target).get(path_id, ('component', path_id))
        if obj.class_id == MONO_SCRIPT:
            return ('script',) + script_key(obj)
        name = safe_name(obj)
        page = ATLAS_PAGE.fullmatch(name or '')
        if page:
            return (base, obj.type.name, 'atlas page', page.group(1), page.group(4))
        if not name:
            return (base, obj.type.name, path_id)  # unnamed: only its numbering identifies it
        return (base, obj.type.name, name)


def script_key(obj):
    tree = obj.read_typetree()
    return (tree.get('m_AssemblyName'), tree.get('m_Namespace'), tree.get('m_ClassName'))


def pptr(raw):
    return int.from_bytes(raw[16:20], 'little', signed=True), int.from_bytes(raw[20:28], 'little', signed=True)


def safe_name(obj):
    try:
        return obj.peek_name()
    except Exception:
        return None


def describe(obj):
    return {'path_id': obj.path_id, 'class': obj.type.name, 'name': safe_name(obj)}


def read_tree(obj):
    """The object's fields; a tolerant read when the built-in layout is a few bytes off."""
    nodes = None
    if obj.class_id == MONO_BEHAVIOUR:
        from source import repair_string_arrays
        nodes = obj._get_typetree_node()
        repair_string_arrays(nodes)
    try:
        return obj.read_typetree(nodes=nodes), True
    except ValueError:
        return obj.read_typetree(nodes=nodes, check_read=False), False


def is_pptr(value):
    return isinstance(value, dict) and set(value) == {'m_FileID', 'm_PathID'}


def short(value):
    text = repr(value)
    return text if len(text) <= 120 else text[:117] + '...'


def field_diff(copy_a, file_a, ta, copy_b, file_b, tb, path='', out=None, limit=40):
    """Field paths where two read objects differ, PPtrs compared by what they name."""
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if is_pptr(ta) and is_pptr(tb):
        if ta != tb:
            ia, ib = copy_a.identity(file_a, ta), copy_b.identity(file_b, tb)
            if ia != ib:
                out.append({'field': path or '.', 'a': short(ia), 'b': short(ib)})
        return out
    if isinstance(ta, dict) and isinstance(tb, dict):
        for key in sorted(set(ta) | set(tb)):
            if key not in ta or key not in tb:
                out.append({'field': f'{path}.{key}', 'only_in': 'a' if key in ta else 'b'})
            else:
                field_diff(copy_a, file_a, ta[key], copy_b, file_b, tb[key], f'{path}.{key}', out, limit)
        return out
    if isinstance(ta, (list, tuple)) and isinstance(tb, (list, tuple)):
        if len(ta) != len(tb):
            out.append({'field': path, 'lengths': [len(ta), len(tb)]})
            return out
        for i, (x, y) in enumerate(zip(ta, tb)):
            field_diff(copy_a, file_a, x, copy_b, file_b, y, f'{path}[{i}]', out, limit)
        return out
    if ta != tb:
        out.append({'field': path, 'a': short(ta), 'b': short(tb)})
    return out


class Result:
    def __init__(self, name):
        self.data = {'file': name, 'objects': 0, 'identical': Counter(), 'expected': Counter(),
                     'findings': {'expected': [], 'unexplained': []}}

    def count(self, tier, label):
        self.data[tier][label] += 1

    def finding(self, tier, kind, **details):
        self.data['findings'][tier].append({'kind': kind, **details})
        if tier == 'expected':
            self.count('expected', kind)


def keyed(copy, file, obj):
    """The key a renumbered object is paired by, or None to pair it on path_id."""
    if obj.class_id == MONO_SCRIPT:
        return ('script',) + script_key(obj)
    if obj.class_id == MONO_BEHAVIOUR:
        return copy.component_keys(file).get(obj.path_id)
    return None


def pair_objects(a, fa, b, fb, result):
    """Pairs (pid_a, pid_b); keyed classes by key, the rest by path_id, leftovers by class and name."""
    def keys(copy, file):
        found, seen = {}, Counter()
        for pid in sorted(file.objects):
            obj = file.objects[pid]
            if obj.class_id in (MONO_SCRIPT, MONO_BEHAVIOUR):
                key = keyed(copy, file, obj)
                if key is not None:
                    seen[key] += 1
                    found[pid] = key + (seen[key] - 1,)  # duplicates in path_id order
        return found
    ka, kb = keys(a, fa), keys(b, fb)
    by_key_b = {k: p for p, k in kb.items()}
    pairs, used_b = [], set()
    for pid in sorted(fa.objects):
        if pid in ka:
            partner = by_key_b.get(ka[pid])
        else:
            partner = pid if pid in fb.objects and pid not in kb else None
        if partner is not None:
            pairs.append((pid, partner))
            used_b.add(partner)
    paired_a = {p for p, _ in pairs}
    left_a = [p for p in fa.objects if p not in paired_a]
    left_b = [p for p in fb.objects if p not in used_b]
    # Leftovers: pair by class and name where that is unique on both sides.
    def named(file, pids):
        groups = defaultdict(list)
        for pid in pids:
            obj = file.objects[pid]
            groups[(obj.type.name, safe_name(obj))].append(pid)
        return {k: v[0] for k, v in groups.items() if len(v) == 1 and k[1]}
    na, nb = named(fa, left_a), named(fb, left_b)
    for key in sorted(set(na) & set(nb), key=str):
        pairs.append((na[key], nb[key]))
    # Unnamed leftovers: pair byte-identical objects of one class.
    def by_bytes(file, pids, taken):
        groups = defaultdict(list)
        for pid in pids:
            if pid not in taken:
                obj = file.objects[pid]
                groups[(obj.class_id, hashlib.sha256(obj.get_raw_data()).hexdigest())].append(pid)
        return {k: v[0] for k, v in groups.items() if len(v) == 1}
    ba = by_bytes(fa, left_a, {p for p, _ in pairs})
    bb = by_bytes(fb, left_b, {p for _, p in pairs})
    for key in set(ba) & set(bb):
        pairs.append((ba[key], bb[key]))
    matched_a = {p for p, _ in pairs}
    matched_b = {p for _, p in pairs}
    for side, file, pids, copy in (('a', fa, left_a, a), ('b', fb, left_b, b)):
        for pid in pids:
            if pid in (matched_a if side == 'a' else matched_b):
                continue
            obj = file.objects[pid]
            info = describe(obj)
            if obj.class_id == MONO_SCRIPT:
                key = script_key(obj)
                info['script'] = key
                if key[0] in PLATFORM_ASSEMBLIES or key in PLATFORM_CLASSES:
                    result.finding('expected', f'platform script only in {side}', **info)
                    continue
            result.finding('unexplained', f'object only in {side}', **info)
    renumbered = Counter(fa.objects[p].type.name for p, q in pairs if p != q)
    for name, n in renumbered.items():
        result.data['identical'][f'{name} renumbered'] += n
    return pairs


def compare_pair(a, fa, oa, b, fb, ob, result, textures, managed):
    if oa.class_id != ob.class_id:
        result.finding('unexplained', 'class differs', path_id=oa.path_id, a=oa.type.name, b=ob.type.name)
        return
    ra, rb = oa.get_raw_data(), ob.get_raw_data()
    if ra == rb:
        return
    cid = oa.class_id
    if cid == MONO_BEHAVIOUR and len(ra) == len(rb) and ra[:16] == rb[:16] and ra[28:] == rb[28:]:
        # Pairing already proved both PPtrs name the same script.
        result.count('expected', 'm_Script PPtr')
        return
    if cid == PRELOAD_DATA:
        result.count('expected', 'platform preload list')
        return
    if cid == SHADER:
        if oa.peek_name() == ob.peek_name():
            result.count('expected', 'platform shader')
        else:
            result.finding('unexplained', 'Shader name differs', **describe(oa), b=ob.peek_name())
        return
    if cid in (TEXTURE_2D, CUBEMAP, TEXTURE_3D, TEXTURE_2D_ARRAY, CUBEMAP_ARRAY):
        textures.append((oa, ob))
        return
    if cid == MONO_BEHAVIOUR:
        a.use_generator(managed)
        b.use_generator(managed)  # the gameplay assemblies match (IL comparison)
    try:
        (ta, exact_a), (tb, exact_b) = read_tree(oa), read_tree(ob)
    except Exception as error:
        result.finding('unexplained', 'object differs (unreadable)', **describe(oa), error=repr(error)[:200])
        return
    fields = field_diff(a, fa, ta, b, fb, tb)
    if cid == MONO_BEHAVIOUR:
        fields = [f for f in fields if f['field'] != '.m_Script']  # compared by script identity
    if not fields:
        result.count('identical', f'references renumbered ({oa.type.name})')
        return
    entry = {**describe(oa), 'fields': fields, 'exact_read': exact_a and exact_b}
    if cid == MONO_SCRIPT:
        entry['script'] = script_key(oa)
    if oa.type.name in PLATFORM_SETTINGS:
        result.finding('expected', 'platform settings', **entry)
    elif cid == VIDEO_CLIP:
        result.finding('expected', 'video encoding', **entry)
    elif cid == MONO_BEHAVIOUR and all(f['field'].startswith('.videoFile') for f in fields):
        result.finding('expected', 'video file metadata', **entry)
    else:
        result.finding('unexplained', 'fields differ', **entry)


def texture_key(tree):
    page = ATLAS_PAGE.fullmatch(tree.get('m_Name') or '')
    if page:  # an atlas page: its number and atlas, not its format or content hash
        return ('atlas page', page.group(1), page.group(4), tree.get('m_Width'), tree.get('m_Height'))
    return (tree.get('m_Name'), tree.get('m_Width'), tree.get('m_Height'))


def check_textures(pairs, result):
    """Differing textures: name and size per pair or, for atlas pages a platform renumbered, as a set."""
    left, right = Counter(), Counter()
    for oa, ob in pairs:
        ta, tb = oa.read_typetree(), ob.read_typetree()
        ka, kb = texture_key(ta), texture_key(tb)
        fa, fb = ta.get('m_TextureFormat'), tb.get('m_TextureFormat')
        result.count('expected', 'platform texture' if fa == fb else f'platform texture (format {fa} -> {fb})')
        if ka != kb:
            left[ka] += 1
            right[kb] += 1
    if left != right:
        result.finding('unexplained', 'texture set differs',
                       only_a=[list(k) for k in left - right], only_b=[list(k) for k in right - left])
    elif left:
        result.data['identical']['atlas pages renumbered'] += sum(left.values())


def scene_names(directory):
    copy = Copy(directory)
    gm = copy.file('globalgamemanagers')
    for obj in gm.objects.values():
        if obj.type.name == 'BuildSettings':
            return obj.read_typetree(check_read=False).get('scenes', [])
    return []


def compare_serialized(name, dir_a, dir_b):
    a, b = Copy(dir_a), Copy(dir_b)
    fa, fb = a.file(name), b.file(name)
    result = Result(name)
    result.data['platforms'] = [str(fa.target_platform), str(fb.target_platform)]
    if fa.unity_version != fb.unity_version:
        result.finding('unexplained', 'Unity version differs', a=fa.unity_version, b=fb.unity_version)
    ext_a = [e.path for e in fa.externals]
    ext_b = [e.path for e in fb.externals]
    if ext_a != ext_b:
        result.finding('unexplained', 'externals differ', a=ext_a, b=ext_b)
    textures = []
    pairs = pair_objects(a, fa, b, fb, result)
    result.data['objects'] = len(pairs)
    for pa, pb in pairs:
        compare_pair(a, fa, fa.objects[pa], b, fb, fb.objects[pb], result, textures, Path(dir_a) / 'Managed')
    check_textures(textures, result)
    return result.data


def stream_ranges(file, stream):
    """{path_id: (class_id, offset, size)} for every object whose payload lives in `stream`."""
    out = {}
    for pid, obj in file.objects.items():
        if obj.class_id not in STREAMING:
            continue
        tree = obj.read_typetree(check_read=False)
        for field in ('m_StreamData', 'm_Resource', 'm_ExternalResources'):
            info = tree.get(field)
            if not isinstance(info, dict):
                continue
            path = info.get('path', info.get('m_Source', ''))
            size = info.get('size', info.get('m_Size', 0))
            if size and path.replace('\\', '/').rsplit('/', 1)[-1] == stream.rsplit('/', 1)[-1]:
                out[pid] = (obj.class_id, info.get('offset', info.get('m_Offset', 0)), size)
    return out


def compare_stream(name, dir_a, dir_b):
    """A differing .resS / .resource: every non-platform payload in it must be byte-identical."""
    result = Result(name)
    owner = stream_owner(name)
    a, b = Copy(dir_a), Copy(dir_b)
    fa, fb = (a.file(owner), b.file(owner)) if owner else (None, None)
    if fa is None or fb is None:
        result.finding('unexplained', 'stream file without its owner', owner=owner)
        return result.data
    ranges_a, ranges_b = stream_ranges(fa, name), stream_ranges(fb, name)
    with open(Path(dir_a) / name, 'rb') as sa, open(Path(dir_b) / name, 'rb') as sb:
        for pa, pb in pair_objects(a, fa, b, fb, Result(name)):
            if pa not in ranges_a and pb not in ranges_b:
                continue
            cid = (ranges_a.get(pa) or ranges_b.get(pb))[0]
            if cid in PLATFORM_PAYLOAD:
                result.count('expected', f'platform payload ({fa.objects[pa].type.name})')
                continue
            if pa not in ranges_a or pb not in ranges_b:
                result.finding('unexplained', 'payload streamed in one copy only', **describe(fa.objects[pa]))
                continue
            (_, oa, na), (_, ob, nb) = ranges_a[pa], ranges_b[pb]
            sa.seek(oa)
            sb.seek(ob)
            if na == nb and sa.read(na) == sb.read(nb):
                result.count('identical', f'streamed payload ({fa.objects[pa].type.name})')
            else:
                result.finding('unexplained', 'streamed payload differs', **describe(fa.objects[pa]), sizes=[na, nb])
    result.data['objects'] = sum(result.data['identical'].values()) + sum(result.data['expected'].values())
    return result.data


def compare_file(name, dir_a, dir_b):
    pa, pb = Path(dir_a) / name, Path(dir_b) / name
    if pa.stat().st_size == pb.stat().st_size and sha256(pa) == sha256(pb):
        return {'file': name, 'byte_identical': True}
    try:
        if is_serialized(name):
            return compare_serialized(name, dir_a, dir_b)
        if stream_owner(name):
            return compare_stream(name, dir_a, dir_b)
    except Exception as error:  # a reader failure is itself a finding, not a pass
        result = Result(name)
        result.finding('unexplained', 'reader failed', error=repr(error)[:300])
        return result.data
    result = Result(name)
    tier = 'expected' if name in PLATFORM_FILES else 'unexplained'
    result.finding(tier, 'platform file differs' if tier == 'expected' else 'file differs',
                   sizes=[pa.stat().st_size, pb.stat().st_size])
    return result.data


def listing(directory):
    return {p.relative_to(directory).as_posix() for p in directory.rglob('*') if p.is_file()}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('a', help='first install (or its *_Data folder): the cook input')
    parser.add_argument('b', help='second install (or its *_Data folder)')
    parser.add_argument('--jobs', type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument('--only', nargs='*', help='compare just these data-relative files')
    parser.add_argument('--report', type=Path, default=ROOT / '.hkpsx/source-compare.json')
    args = parser.parse_args()
    dir_a, dir_b = data_dir(args.a), data_dir(args.b)
    files_a, files_b = listing(dir_a), listing(dir_b)
    skipped = sorted(n for n in files_a | files_b if n.startswith(NOT_COMPARED))
    common = sorted(n for n in files_a & files_b if not n.startswith(NOT_COMPARED))
    if args.only:
        common = [n for n in common if n in set(args.only)]
    only = {side: sorted(n for n in files - other if not n.startswith(NOT_COMPARED))
            for side, files, other in (('a', files_a, files_b), ('b', files_b, files_a))}
    common.sort(key=lambda n: -(dir_a / n).stat().st_size)  # long files first
    results = []
    with ProcessPoolExecutor(args.jobs) as pool:
        for i, result in enumerate(pool.map(compare_file, common, [dir_a] * len(common),
                                            [dir_b] * len(common), chunksize=1), 1):
            results.append(result)
            if i % 200 == 0 or i == len(common):
                print(f'  {i}/{len(common)} files', file=sys.stderr, flush=True)
    results.sort(key=lambda r: r['file'])
    scenes = scene_names(dir_a)
    for r in results:
        match = re.fullmatch(r'level(\d+)', r['file'])
        if match and int(match.group(1)) < len(scenes):
            r['scene'] = scenes[int(match.group(1))]
    totals = {tier: Counter() for tier in ('identical', 'expected')}
    findings = {'expected': Counter(), 'unexplained': []}
    for r in results:
        for tier in totals:
            totals[tier].update(r.get(tier, {}))
        for f in r.get('findings', {}).get('unexplained', []):
            findings['unexplained'].append({'file': r['file'], **({'scene': r['scene']} if 'scene' in r else {}), **f})
    for side in ('a', 'b'):
        for name in only[side]:
            findings['unexplained'].append({'file': name, 'kind': f'file only in {side}'})
    summary = {
        'a': str(dir_a), 'b': str(dir_b),
        'files_compared': len(results),
        'byte_identical_files': sum(1 for r in results if r.get('byte_identical')),
        'objects_compared': sum(r.get('objects', 0) for r in results),
        'identical_up_to_numbering': dict(sorted(totals['identical'].items())),
        'expected_platform_differences': dict(sorted(totals['expected'].items())),
        'unexplained': len(findings['unexplained']),
        'unexplained_by_kind': dict(Counter(f"{f['kind']} ({f.get('class', '')})" for f in findings['unexplained'])),
        'not_compared': len(skipped),
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps({'summary': summary, 'unexplained': findings['unexplained'],
                                       'not_compared': skipped, 'files': results},
                                      indent=1, default=str) + '\n')
    print(json.dumps(summary, indent=1, default=str))
    for f in findings['unexplained']:
        print('UNEXPLAINED', json.dumps(f, default=str)[:400])
    print(f'Report: {args.report}')
    return 1 if findings['unexplained'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
