//! Verify the image produced by the original iOS CoreGraphics.

use std::process::ExitCode;

const WIDTH: usize = 320;
const HEIGHT: usize = 192;
const HEADER: &[u8] = b"P6\n320 192\n255\n";

fn main() -> ExitCode {
    match check() {
        Ok(()) => {
            println!("PASS: firmware CoreGraphics rendered the expected pixels");
            ExitCode::SUCCESS
        }
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}

fn check() -> Result<(), String> {
    let filename = std::env::args_os()
        .nth(1)
        .ok_or("usage: check-frame FRAME.ppm")?;
    let data = std::fs::read(filename).map_err(|error| error.to_string())?;
    let pixels = data
        .strip_prefix(HEADER)
        .filter(|pixels| pixels.len() == WIDTH * HEIGHT * 3)
        .ok_or("Expected a complete 320 x 192 RGB frame")?;
    for (x, y, expected) in [
        (10, 10, [13, 26, 38]),
        (88, 129, [56, 179, 184]),
        (232, 61, [227, 120, 74]),
        (160, 95, [237, 197, 120]),
    ] {
        let offset = (y * WIDTH + x) * 3;
        let pixel = &pixels[offset..offset + 3];
        if pixel
            .iter()
            .zip(expected)
            .any(|(&actual, reference)| actual.abs_diff(reference) > 2)
        {
            return Err(format!(
                "Unexpected pixel at ({x}, {y}): expected {expected:?}, found {pixel:?}"
            ));
        }
    }
    Ok(())
}
