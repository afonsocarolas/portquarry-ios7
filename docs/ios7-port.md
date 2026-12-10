# Porting PortQuarry to iOS 7 (iPhone5,3 7.0.1, 11A470a)

Survey of what ties the runtime to iPhone3,1 iOS 6.0 (10A403), and a staged plan for
loosening it. Every stage keeps iOS 6 working exactly as it does today.

## Where things stand

| Piece | iOS 6 (10A403) | iOS 7 (11A470a) | Status |
|---|---|---|---|
| Root image | encrcdsa v2, HFS+ | the same | `unpack-ios-firmware` unpacks it |
| CPU | ARMv7 | ARMv7s: SDIV/UDIV, VFPv4 | done in `cpu/` |
| Mach-O loader | ARMv6, ARMv7 | ARMv7s | done in `runtime/src/macho.rs` |
| Shared cache | `dyld_shared_cache_armv7`, checked by SHA-256 | `dyld_shared_cache_armv7s`, 682 images, mapped at 0x2c000000–0x3bd7f000 | not read |
| Fixed guest addresses | 342 values the runtime hooks, calls or reads | every one moves | see below |

## The fixed addresses

`runtime/src` holds 529 literals in the shared cache range (342 distinct values) in 18 files.
The counts by kind are approximate: they come from how each line names its address.

| Kind | Literals | Where | How to find them on another build |
|---|---|---|---|
| Exported functions named in the code | ~173 | `gles/names.rs` (157 `gl*`), `audio_queue.rs` | export trie of each cache image |
| Functions named in a comment or `const` | ~80 | `system_sound.rs`, `uikit.rs`, `camera.rs`, `lifecycle.rs`, `pattern_tiles.rs`, `gles/shared.rs`, `gles/drawable.rs` | exports, or local symbols |
| Internal hooks labelled only by an operation | ~193 | `gles.rs` (92), `gles/shader.rs`, `gles/fixed.rs`, `gles/geometry.rs`, `openal.rs` | local symbols, once each address has a name |
| Unnamed addresses | ~77 | `uikit.rs` (69, compositor routines), `process.rs` (6, trampoline data) | local symbols; some are inside functions |
| Data: selectors, notification names, globals | a few | `lifecycle.rs`, `uikit.rs` (`CURRENT_APPLICATION`) | exported data symbols; selector strings by name |

Besides addresses, some constants are byte offsets into iOS 6 code or structures, such as the
window list offsets at the top of `uikit.rs`. They need the same treatment but are not in the
count above.

### The key finding

The iOS 7 cache keeps its local symbol table: 767,442 symbols for 630 images, including
OpenGL internals (`_gli*`, `_glr*`), Objective-C methods (`-[EAGLContext initWithAPI:]`) and
CoreGraphics drawing internals (`_ripc*`). If 10A403's cache does the same, nearly every
fixed address can be given a name automatically, and the names can be looked up in iOS 7.

## Plan

1. **Name every iOS 6 address.** Unpack 10A403 on the PC (it is the IPSW the app downloads)
   and write a tool that maps each of the 342 values to `image + symbol + offset` using the
   exports and the local symbol table. Output: a table to review, not code.
2. **Read any shared cache.** Teach `runtime/src/firmware.rs` to open `armv7s` as well as
   `armv7`, keep the 10A403 hash check for iOS 6, and add symbol lookup by name to the cache
   reader.
3. **Replace literals with names, one file at a time.** Start with `gles/names.rs` and the
   other exported names; resolve at start-up and fail clearly when a symbol is missing. iOS 6
   must give the same addresses, which a test can check against the old literals.
4. **Internal hooks.** Move `gles.rs`, `shader.rs`, `fixed.rs`, `geometry.rs` and `openal.rs`
   to local-symbol names. Where iOS 7 renamed or inlined a function, decide case by case.
5. **Make speed-ups optional.** The `uikit.rs` compositor routines replace CoreGraphics
   internals with native code. Skip any that do not resolve, so they cost speed, not
   correctness.
6. **Boot iOS 7.** Run `launchd`, then `backboardd`, with tracing, and work through the
   missing Mach traps, syscalls and daemons iOS 7 expects. This is open-ended.

Stages 1–3 are mechanical and testable against iOS 6. Stage 4 needs judgement per hook.
Stage 6 is where the real unknowns are: new daemons, new IOKit services and iOS 7's
graphics, which leans harder on OpenGL ES for blur and translucency.
