# hk-psx working instructions

## Objective

Build a native Hollow Knight port for original PS1 hardware using the user's
Windows build of the game as build input (see "Local inputs and scope"), with a
reproducible bring-your-own-assets workflow like the sibling hl-psx project. Begin with an authentic playable
room and expand toward the full game. Do not confuse a prototype with a
complete port or promise full compatibility before investigating the source.

## First reads

Read README.md, docs/BOOTSTRAP.md and NEXT_PROMPT.md. Re-run tools/doctor.py
because Steam may still be installing or updating. Check applicable local
instructions before working in another repository. Use the psoxide-debug
skill for guest build, emulator and hardware work.

## Implementation

- Prefer Rust and the existing PSoXide SDK for the guest. Select and record
  an exact tested SDK revision and toolchain after examining current siblings.
- Separate host tools, cooked formats and the no_std guest. Python is fine
  for initial analysis. Do not place extraction libraries in the guest.
- Observe the installed Unity version, assemblies, serialization and content
  systems before choosing extractors. Distinguish observations from hypotheses.
- Derive room geometry, sprites, animation and gameplay parameters from the
  local original where possible. Record unresolved behaviours and unsupported
  object types. Do not silently replace the game with generic platforming.
- Keep simulation deterministic and use bounded pools and fixed-point guest
  arithmetic. Make overflow, fractional precision and memory use explicit.
- Measure RAM, stack, VRAM, SPU RAM, primitive counts and CD access. Target
  responsive 60 Hz simulation; rendering cadence must be justified by evidence.
- Use true VBlank pacing, the current R3000 hazard mitigation and final-binary
  hazard checks, and nightly Cargo trim-paths where supported. Verify current
  build mechanics instead of copying stale commands blindly.
- Use existing SDK subsystems before inventing hardware drivers. Do not import
  the 3D engine wholesale without a measured need.

## Local inputs and scope

- Keep exactly one playable disc pair: `~/Downloads/ps1 games/Hollow Knight (hk-psx).bin` and
  `Hollow Knight (hk-psx).cue` (an install removes a pair left under the old name `hk-psx.*`). The user explicitly rejected candidate, baseline and telemetry
  copies. Update the main pair with the current build; do not leave an older
  version under the main name. Keep diagnostic reports/maps/captures internally.
  An explicit telemetry build replaces this same pair. Report unresolved replay
  failures honestly; a successful build does not imply seamless performance.

- The cook input is always a Windows build of the game (hollow_knight.exe
  beside hollow_knight_Data). On this fork it is the private copy at
  `~/hk-source/windows/` (a copy of the Windows depot kept outside Steam, so a
  Steam update cannot change the input); tools/doctor.py selects it first,
  `--hollow-knight DIR` or `HK_DIR` override it, and a Steam install in
  CrossOver (macOS) or Proton (Linux) is the fallback. Re-derive all version,
  assembly and asset-format assumptions from the Windows files.
- A native build is the hkref oracle only, never cook input and never a
  fallback when Windows discovery fails: `~/hk-source/linux/` (the Linux depot)
  on Linux, the macOS Steam copy on macOS. Both copies are Steam build
  22529139, Unity 6000.0.61f1, Mono. `tools/compare_sources.py` checks a native
  copy against the Windows one object by object; rerun it after either changes
  and read its unexplained differences before trusting the oracle in the scenes
  it names.
- Steam files, the `~/hk-source` copies and saves are read-only build inputs.
  Do not change them.
- Disc images must ALWAYS and ONLY be written to `~/Downloads/ps1 games/`,
  the user's PS1 library. This includes temporary and diagnostic BIN/CUE images.
  Do not retain duplicate discs in this repository, even in ignored directories.
- All other game assets, converted data, decompilations and captures
  stay in the ignored directories documented in README.md. Record hashes and
  source IDs in local provenance reports. Keep shared docs free of asset dumps.
- Work in hk-psx. Read sibling projects for patterns; only change a sibling
  when necessary for a demonstrated blocker and explain that change.
- Do not publish, push a remote, burn a disc or alter Steam settings as part
  of routine development. This fork (origin dmelhado/hk-psx, upstream
  EBonura/hk-psx) changes upstream's source rules above; ask before pushing or
  opening pull requests.
- Check licenses before reusing code. Use lawful local inputs and public
  documentation; do not rely on leaked source or redistribute retail content.

## Validation and handoff

Smoke-test the actual final EXE/CUE in PSoXide and inspect gameplay captures.
Guest telemetry flags and current frontend CLI must be verified before
interpreting measurements. Emulator wall-clock speed is not PS1 performance;
GPU/DMA/CD timing limitations mean hardware claims require hardware evidence.
Keep a reproducible route, commands, logs and images for each milestone.
Update docs/STATUS.md when implementation begins with what works, what is
missing, current commands, evidence and the next concrete step. Never report
unrun tests, unobserved timings or placeholder gameplay as original-game parity.
