//! iOS 6's interface sounds: the lock and unlock clicks, the keyboard's tock, the camera shutter
//! and the rest that SpringBoard and the system apps play with `AudioServicesPlaySystemSound`.
//! On a phone, the system sound server plays them from /System/Library/Audio/UISounds; here the
//! runtime reads the same files from the firmware and sends them to the host's audio output.

use std::collections::HashMap;

#[cfg(target_os = "android")]
use crate::android_audio::PcmStream;
#[cfg(target_vendor = "apple")]
use crate::openal::PcmStream;

/// One sample rate and layout for every sound, so the host stream never has to reopen.
pub(crate) const RATE: u32 = 44_100;
pub(crate) const CHANNELS: u32 = 2;
/// The longest sound worth playing: ringtones and alarms loop on a phone and are not wanted here.
const LONGEST_SECONDS: usize = 4;

/// The sound file for one of iOS 6's predefined system sound IDs.
pub(crate) fn file(id: u32) -> Option<&'static str> {
    Some(match id {
        1000 => "new-mail.caf",
        1001 => "mail-sent.caf",
        1002 | 1015 => "Voicemail.caf",
        1003 => "ReceivedMessage.caf",
        1004 => "SentMessage.caf",
        1006 => "low_power.caf",
        1007 | 1012 => "sms-received1.caf",
        1008 => "sms-received2.caf",
        1009 => "sms-received3.caf",
        1010 => "sms-received4.caf",
        1013 => "sms-received5.caf",
        1014 => "sms-received6.caf",
        1057 | 1103 => "Tink.caf",
        1100 => "lock.caf",
        1101 => "unlock.caf",
        1104 | 1105 | 1306 => "Tock.caf",
        1106 => "beep-beep.caf",
        1107 => "RingerChanged.caf",
        1108 => "photoShutter.caf",
        1109 => "shake.caf",
        1110 => "jbl_begin.caf",
        1111 => "jbl_confirm.caf",
        1112 => "jbl_cancel.caf",
        1113 => "begin_record.caf",
        1114 => "end_record.caf",
        1115 => "jbl_ambiguous.caf",
        1116 => "jbl_no_match.caf",
        1117 => "begin_video_record.caf",
        1118 => "end_video_record.caf",
        1200 => "dtmf-0.caf",
        1201 => "dtmf-1.caf",
        1202 => "dtmf-2.caf",
        1203 => "dtmf-3.caf",
        1204 => "dtmf-4.caf",
        1205 => "dtmf-5.caf",
        1206 => "dtmf-6.caf",
        1207 => "dtmf-7.caf",
        1208 => "dtmf-8.caf",
        1209 => "dtmf-9.caf",
        1210 => "dtmf-star.caf",
        1211 => "dtmf-pound.caf",
        1254 => "long_low_short_high.caf",
        1255 => "short_double_high.caf",
        1256 => "short_low_high.caf",
        1257 | 1258 => "short_double_low.caf",
        1259 => "middle_9_short_double_low.caf",
        _ => return None,
    })
}

/// Reads a CAF file of 16-bit linear PCM, the format of every iOS 6 interface sound, as
/// little-endian samples at `RATE` in `CHANNELS`.
pub(crate) fn decode(bytes: &[u8]) -> Option<Vec<u8>> {
    if bytes.get(..4)? != b"caff" {
        return None;
    }
    let mut format = None;
    let mut data = None;
    let mut offset = 8;
    while offset + 12 <= bytes.len() {
        let kind = &bytes[offset..offset + 4];
        let size = i64::from_be_bytes(bytes[offset + 4..offset + 12].try_into().ok()?);
        let start = offset + 12;
        // A data chunk of size -1 runs to the end of the file.
        let end = if size < 0 { bytes.len() } else { start.checked_add(usize::try_from(size).ok()?)? };
        let chunk = bytes.get(start..end.min(bytes.len()))?;
        match kind {
            b"desc" if chunk.len() >= 32 => {
                let rate = f64::from_be_bytes(chunk[0..8].try_into().ok()?);
                let id = &chunk[8..12];
                let flags = u32::from_be_bytes(chunk[12..16].try_into().ok()?);
                let channels = u32::from_be_bytes(chunk[24..28].try_into().ok()?);
                let bits = u32::from_be_bytes(chunk[28..32].try_into().ok()?);
                if id != b"lpcm" || bits != 16 || flags & 1 != 0 || !matches!(channels, 1 | 2) {
                    return None;
                }
                format = Some((rate, channels as usize, flags & 2 != 0));
            }
            // The data chunk starts with an edit count.
            b"data" if chunk.len() >= 4 => data = Some(&chunk[4..]),
            _ => (),
        }
        offset = end;
    }
    let (rate, channels, little_endian) = format?;
    if !(8_000.0..=96_000.0).contains(&rate) {
        return None;
    }
    let frames: Vec<[i16; 2]> = data?
        .chunks_exact(2 * channels)
        .map(|frame| {
            let sample = |index: usize| {
                let pair = [frame[2 * index], frame[2 * index + 1]];
                if little_endian { i16::from_le_bytes(pair) } else { i16::from_be_bytes(pair) }
            };
            [sample(0), sample(channels - 1)]
        })
        .collect();
    if frames.is_empty() {
        return None;
    }
    // Linear resampling is enough for short interface sounds.
    let count = ((frames.len() as f64 * f64::from(RATE) / rate) as usize).clamp(1, RATE as usize * LONGEST_SECONDS);
    let step = rate / f64::from(RATE);
    let mut output = Vec::with_capacity(count * 4);
    for index in 0..count {
        let position = index as f64 * step;
        let before = (position as usize).min(frames.len() - 1);
        let after = (before + 1).min(frames.len() - 1);
        let weight = position - before as f64;
        for channel in 0..2 {
            let value = f64::from(frames[before][channel]) * (1.0 - weight)
                + f64::from(frames[after][channel]) * weight;
            output.extend((value.round() as i16).to_le_bytes());
        }
    }
    Some(output)
}

/// Plays interface sounds on the host, each file decoded once.
pub(crate) struct UiSounds {
    decoded: HashMap<&'static str, Option<Vec<u8>>>,
    enabled: bool,
    #[cfg(any(target_vendor = "apple", target_os = "android"))]
    output: Option<PcmStream>,
}

impl UiSounds {
    pub(crate) fn new(enabled: bool) -> Self {
        Self {
            decoded: HashMap::new(),
            enabled,
            #[cfg(any(target_vendor = "apple", target_os = "android"))]
            output: None,
        }
    }

    pub(crate) fn set_enabled(&mut self, enabled: bool) {
        self.enabled = enabled;
        #[cfg(any(target_vendor = "apple", target_os = "android"))]
        if let Some(output) = &mut self.output {
            output.set_enabled(enabled);
        }
    }

    /// Plays a predefined system sound, reading its file from the firmware through `read`.
    /// Returns whether the host took it.
    pub(crate) fn play(&mut self, id: u32, read: impl FnOnce(&str) -> Option<Vec<u8>>) -> bool {
        if !self.enabled {
            return false;
        }
        let Some(name) = file(id) else {
            return false;
        };
        let Some(samples) = self
            .decoded
            .entry(name)
            .or_insert_with(|| read(&format!("/System/Library/Audio/UISounds/{name}")).as_deref().and_then(decode))
            .as_deref()
        else {
            return false;
        };
        #[cfg(any(target_vendor = "apple", target_os = "android"))]
        {
            let output = self.output.get_or_insert_with(|| PcmStream::new(true));
            let played = output.submit(samples, RATE, CHANNELS);
            output.start();
            played
        }
        #[cfg(not(any(target_vendor = "apple", target_os = "android")))]
        {
            let _ = samples;
            false
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn caf(rate: f64, channels: u32, flags: u32, samples: &[u8]) -> Vec<u8> {
        let mut bytes = b"caff\0\x01\0\0".to_vec();
        bytes.extend(b"desc");
        bytes.extend(32i64.to_be_bytes());
        bytes.extend(rate.to_be_bytes());
        bytes.extend(b"lpcm");
        bytes.extend(flags.to_be_bytes());
        bytes.extend((2 * channels).to_be_bytes());
        bytes.extend(1u32.to_be_bytes());
        bytes.extend(channels.to_be_bytes());
        bytes.extend(16u32.to_be_bytes());
        bytes.extend(b"data");
        bytes.extend((samples.len() as i64 + 4).to_be_bytes());
        bytes.extend([0; 4]);
        bytes.extend(samples);
        bytes
    }

    #[test]
    fn decodes_both_byte_orders_into_stereo_at_the_output_rate() {
        // Little-endian stereo at the output rate passes through unchanged.
        let stereo: Vec<u8> = [100i16, -100, 200, -200].iter().flat_map(|s| s.to_le_bytes()).collect();
        assert_eq!(decode(&caf(44_100.0, 2, 2, &stereo)).unwrap(), stereo);
        // Big-endian mono is copied to both channels.
        let mono: Vec<u8> = [300i16, -300].iter().flat_map(|s| s.to_be_bytes()).collect();
        let expected: Vec<u8> = [300i16, 300, -300, -300].iter().flat_map(|s| s.to_le_bytes()).collect();
        assert_eq!(decode(&caf(44_100.0, 1, 0, &mono)).unwrap(), expected);
        // Half the rate gives twice the frames.
        assert_eq!(decode(&caf(22_050.0, 1, 0, &mono)).unwrap().len(), 4 * 4);
        // Floating-point samples aren't an interface sound format.
        assert!(decode(&caf(44_100.0, 1, 1, &mono)).is_none());
    }
}
