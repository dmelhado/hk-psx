//! PS3 boot probe (feature `ps3-probe`): a diagnostic disc only, never shipped.
//!
//! The PS3's PS1 emulator froze between the boot splash and the title with nothing on screen to say
//! where. Each `mark` paints both display buffers (VRAM 320x480 at 0,0) one flat colour for the boot
//! step reached, plus up to two 8-digit hex codes drawn as seven-segment digits, all with raw GP0(02h)
//! fills: no texture, no DMA, no state the hang could share. Whatever is on screen when it freezes
//! names the last step that ran. Resident code (not boot-only), so it still runs after the title's
//! module has been installed over the boot pool.
//!
//! Without the feature every call is empty and folds away.

/// Steps, in boot order. Colours are what the photo shows.
pub mod step {
    /// Red: the splash returned.
    pub const SPLASH_DONE: u32 = 1;
    /// Orange: `audio::init` returned (SPU reset and the menu clip upload).
    pub const AUDIO_DONE: u32 = 2;
    /// Yellow: entering the disc directory read (`boot_init`).
    pub const DIR_START: u32 = 3;
    /// Dark red: a directory read failed and is being retried. Code A: the LoadError and the
    /// core's read status; code B: attempts so far.
    pub const DIR_RETRY: u32 = 4;
    /// Green: the disc directory read and checked.
    pub const DIR_DONE: u32 = 5;
    /// Cyan: the world sounds the title plays were read.
    pub const SFX_DONE: u32 = 6;
    /// Blue: `title::open` returned (code A: 1 when the title's code installed).
    pub const TITLE_OPEN: u32 = 7;
    /// Magenta: about to enter the title's code (`title::run`).
    pub const TITLE_RUN: u32 = 8;
}

#[cfg(feature = "ps3-probe")]
mod imp {
    /// 0xBBGGRR per step (index = step).
    const COLOURS: [u32; 9] = [
        0x00_0000, 0x00_00e0, 0x00_80ff, 0x00_e0e0, 0x00_0060, 0x00_c000, 0xc0_c000, 0xe0_0000, 0xe0_00e0,
    ];

    /// Wait (bounded) until the GPU takes a command word.
    fn ready() {
        let _ = psx_io::gpu::try_wait_command_ready(200_000);
    }

    #[inline(never)]
    fn fill(colour: u32, x: u32, y: u32, w: u32, h: u32) {
        ready();
        // Unguarded: straight to the port, never into a recording; nothing else draws at boot.
        psx_io::gpu::write_command_unguarded(0x0200_0000 | colour);
        psx_io::gpu::write_command_unguarded((y << 16) | x);
        psx_io::gpu::write_command_unguarded((h << 16) | w);
    }

    /// Segments a..g (bit 0 = a, top; clockwise; g = middle) for 0..F.
    const SEGMENTS: [u8; 16] = [
        0x3f, 0x06, 0x5b, 0x4f, 0x66, 0x6d, 0x7d, 0x07, 0x7f, 0x6f, 0x77, 0x7c, 0x39, 0x5e, 0x79, 0x71,
    ];

    /// One hex digit, a 48x32 cell at (x, y), in both buffers. Fills snap x and width to 16
    /// pixels, so the vertical strokes are 16 wide with a 16-wide gap between them.
    fn digit(v: u32, x: u32, y: u32) {
        let s = SEGMENTS[(v & 15) as usize];
        // (bit, dx, dy, w, h)
        let parts: [(u8, u32, u32, u32, u32); 7] = [
            (0, 0, 0, 48, 4),    // a
            (1, 32, 0, 16, 16),  // b
            (2, 32, 16, 16, 16), // c
            (3, 0, 28, 48, 4),   // d
            (4, 0, 16, 16, 16),  // e
            (5, 0, 0, 16, 16),   // f
            (6, 0, 14, 48, 4),   // g
        ];
        for buffer in [0u32, 240] {
            for &(bit, dx, dy, w, h) in &parts {
                if s & (1 << bit) != 0 {
                    fill(0xff_ffff, x + dx, buffer + y + dy, w, h);
                }
            }
        }
    }

    /// Eight hex digits, most significant first, as two rows of four (64-pixel pitch).
    fn code(v: u32, y: u32) {
        let mut i = 0;
        while i < 8 {
            digit(v >> (28 - 4 * i), 32 + (i % 4) * 64, y + (i / 4) * 40);
            i += 1;
        }
    }

    pub fn mark(step: u32, a: u32, b: u32) {
        let colour = COLOURS[step as usize % COLOURS.len()];
        fill(colour, 0, 0, 320, 480);
        // The step number itself, top left, for when colours are hard to tell apart in a photo.
        digit(step, 32, 8);
        code(a, 56);
        code(b, 148);
        ready();
    }

    /// Three codes and no step digit (the colour still names the step): rows of 40 lines.
    pub fn mark3(step: u32, a: u32, b: u32, c: u32) {
        let colour = COLOURS[step as usize % COLOURS.len()];
        fill(colour, 0, 0, 320, 480);
        code(a, 4);
        code(b, 84);
        code(c, 164);
        ready();
    }
}

/// Paint the screen for `step` with two codes (see [`step`]).
#[inline(always)]
pub fn mark(step: u32, a: u32, b: u32) {
    #[cfg(feature = "ps3-probe")]
    imp::mark(step, a, b);
    #[cfg(not(feature = "ps3-probe"))]
    let _ = (step, a, b);
}

/// [`mark`] with three codes; the step shows only as the colour.
#[inline(always)]
pub fn mark3(step: u32, a: u32, b: u32, c: u32) {
    #[cfg(feature = "ps3-probe")]
    imp::mark3(step, a, b, c);
    #[cfg(not(feature = "ps3-probe"))]
    let _ = (step, a, b, c);
}

/// The directory read's evidence, set by `disc::Cache::boot_init` on a mismatch: code A is
/// `entry << 16 | field mask << 8`, B and C the top nibble of each header sector's word FNV-1a
/// (sector 0 in B's top nibble, sector 15 in C's bottom one).
#[cfg(feature = "ps3-probe")]
pub static mut DIR_EVIDENCE: [u32; 3] = [0; 3];

