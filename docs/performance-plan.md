# Performance plan

This plan follows PortQuarry 0.5.14. It covers scrolling and dragging in system apps on iPhones without JIT. The gains listed for each stage are estimates. Each stage ends with a measurement on the phones.

## Measurements

We sampled an iPhone 14 with iOS 17.3.1 running 0.5.14 in interpreter mode with Instruments. The script made six slow two-second drags in the Settings list with 60 Hz touches. During the drags the guest thread used 99% of one core, so the frame rate is limited by single-thread speed.

| Where the guest thread's time went | Share |
| --- | ---: |
| Interpreter core (`Cpu::run`, `Cpu::execute`, SIMD) | about 77% |
| Native pixel routines (span sampling and filling, `memmove`, edge setup) | about 17% |
| Runtime (system calls, Mach, scheduling) and the rest | about 6% |

- A frame took about 19.5 ms (51 fps). The host's main thread used 1.4% of a core.
- A frame runs about 1.34 million guest instructions. That is about 90 million instructions per second on the A15, or about 35 clock cycles per guest instruction.
- On a Mac, `drag-benchmark` with `--features profile` put 84% of those instructions in the guest's QuartzCore render server. UIKit, CoreFoundation and the Objective-C runtime together ran about 10%. No single loop stands out: the 200 hottest 256-byte ranges hold 80% of the instructions.
- On the same Mac the JIT cut a Settings frame from 12.1 ms to 6.6 ms of CPU time, so a faster execution engine shortens frames directly.
- The iPhone XR was measured after 0.5.15. A Settings frame there takes about 19.6 ms of CPU time, and the drag runs at 49 fps. [Measurements](compatibility.md#portquarry-0515-interpreter)

The largest groups of interpreted instructions in a Settings frame:

| Guest code | Share of instructions |
| --- | ---: |
| `CA::Render::Updater::prepare_layer` and its helpers | about 14% |
| Polygon pipeline: `CA::OGL::clip_primitives`, `SW::draw_polygon`, `SW::scan_convert`, `SW::scan_convert_thread`, `mix_vertex` | about 19% |
| `CA::OGL::emit_quad` family and `fill_pattern_rect` | about 11% |
| `CA::Shape` intersection, union and subtraction | about 6% |

## Stages

### 0. Measurement

- Record a breakdown for each frame in the diagnostics: guest instructions, time interpreting, time in native routines, and time waiting. `PQ_BENCHMARK=1` now records the guest thread's CPU time at every new frame, in `cpu` of `benchmark.json`.
- Record the time from a touch's timestamp to the frame that shows it on screen.
- Add an iPhone XR baseline, and compare every later stage with the same scripted drags.

### 1. Interpreter core

This is the main work, since the interpreter takes about 77% of a frame.

- **1a. Decode basic blocks.** Today every instruction is looked up in a 12.6 MB direct-mapped table that spends 24 bytes on every two bytes of code, and every instruction checks the budget, the break page, the code epoch and the stop flag. Store decoded blocks contiguously, check at block ends, compute flags lazily, and fuse compares with the branches that follow them. Estimated gain: 1.5 to 1.8 times.
  The first step shipped in 0.5.15: straight runs are decoded once and executed a run at a time, with the checks at the ends of a run. A Settings frame on the iPhone 14 fell from about 19.5 ms to 13.7 ms, and the drag rose from 51 to 58 fps. Lazy flags and fused compares remain. [Measurements](compatibility.md#portquarry-0515-interpreter)
- **1b. Threaded execution.** Dispatch with tail calls, keep guest registers in host registers, and use the host's NZCV flags for the guest's. Stable Rust does not guarantee tail calls, so the handlers need assembly or C with `musttail`. Estimated total gain: 2.5 to 3 times.
- Check both against the CPU tests, `cpu/tools/shadow`, and a block-by-block comparison with the current interpreter.

### 2. Whole render server functions as native routines

- Replace everything below `CA::OGL::SWContext::draw_elements` with Rust: clipping, polygon setup and scan conversion.
- Replace the `CA::Shape` set operations.
- Replace the `emit_quad` family and `fill_pattern_rect`.
- Verify each with `PQ_NATIVE_CHECK=1`. Estimated gain: 25 to 30% fewer interpreted instructions.

The first part shipped in 0.5.16. On the iPhone XR it raised Settings scrolling from 48.8 to about 55 fps, and a frame's CPU time fell from about 19.6 to 17.5 ms. `draw_polygon` and `scan_convert` now run natively up to their calls of the next stage, and the guest makes those calls itself. The checker compares only the registers and memory that are live at that point. The quad emitter's translation path, the pattern tile loop, `mix_vertex`, and the `Bounds` and `Shape` rectangle helpers are native as well. On a Mac with the JIT off, a Settings frame fell from about 1.34 million to 1.04 million interpreted instructions and from about 8.6 ms to 7.6 ms of CPU time. A Home frame fell from about 0.87 million to 0.79 million instructions, with its time unchanged. Still to do: the clipper, which copies every vertex in guest code; `scan_convert_thread`'s setup of each edge; the `CA::Shape` set operations, which allocate memory; and `emit_quad_simple`.

### 3. Pixels and a second core

- Vectorize span sampling and blending with NEON. Estimated gain: half of the 17% spent in pixel routines.
- Draw bands of scanlines on a second core. Running the app's thread beside the render thread would gain 10 to 15% at most, so it comes later.

### 4. Presentation latency

This stage does not raise the frame rate. It can run alongside stage 1. Estimated gain: 20 to 30 ms less delay between the finger and the screen.

- Present from the guest's thread through a Metal layer. A frame now becomes a `CGImage`, crosses to the main thread and is set as `layer.contents`, which costs about one more display refresh.
- Fire the guest's vsync when a commit arrives and align it with the host's `CADisplayLink`. It is now a free-running 60 Hz timer, which adds 8 ms on average.
- Use the host's predicted touches while a finger moves.

### 5. Compositing on the GPU

Exploratory. Compositing on the host's GPU would remove the costs that stages 2 and 3 reduce. It is the largest change and carries the most compatibility risk, so it is assessed last.

## Expected results

The iPhone XR needs a Settings frame of about 14 ms or less for a steady 60 fps, about 30% less than in 0.5.15.

| After | iPhone 14, Settings frame |
| --- | --- |
| 0.5.14 | 19.5 ms, measured |
| Stage 1a, first step | 13.7 ms, measured |
| Stage 1a, complete | about 12 ms |
| Stage 1b | about 9.5 ms |
| Stages 2 and 3 | about 6 to 7 ms |
| Stage 4 | unchanged, with 20 to 30 ms less delay |
