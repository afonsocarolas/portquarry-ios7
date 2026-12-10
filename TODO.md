# TODO

## Waiting on others

- [ ] Test two-finger input on the Pixel 6 in Minecraft PE with 0.5.23: hold the D-pad with one finger and drag to look with another. adb can't inject two fingers at once, so Android multi-touch has only been tested with one finger.
- [ ] [#39](https://github.com/atomsprout/portquarry/issues/39): fingers took turns in 0.5.22. 0.5.23 fixes it; waiting for the reporter to confirm.
- [ ] [#36](https://github.com/atomsprout/portquarry/issues/36): entity lighting in Minecraft PE 0.8.0 and later. Waiting for a retest on 0.5.22, plus the log line that lists the untranslated OpenGL ES functions.
- [ ] [#2](https://github.com/atomsprout/portquarry/issues/2): slow on the iPhone 16 Pro Max. Waiting for a retest on the latest release.

## Next release

- [ ] Investigate Android transitions within the original iOS 6 Settings app. Opening General and going back currently jump between pages. Verify forward and back navigation on Pixel 6 and check for added input or rendering delays.

## Known gaps

See [docs/compatibility.md](docs/compatibility.md) for details.

- [ ] Spotlight search ([#41](https://github.com/atomsprout/portquarry/issues/41)) finds nothing, because the search daemon `searchd` isn't running. SpringBoard's connection to it fails, and the first visit to the search page pauses for about 0.2 s while that happens and the keyboard loads. Later visits are smooth on the Mac.
- [ ] Sounds that apps create from their own files with `AudioServicesCreateSystemSoundID` don't play.
- [ ] Calendar and Reminders can't add entries, because the calendar daemon `calaccessd` isn't running.
- [ ] Photos shows a new Camera photo as black, though the saved JPEG is valid.
- [ ] Camera has no video recording, flash, or camera switching.
- [ ] Mail's account form doesn't bring up the keyboard.
- [ ] Core Motion (`CMMotionManager`) isn't supported, so there's no gyroscope, and apps that read the accelerometer through Core Motion instead of `UIAccelerometer` get nothing.
- [ ] Turn the phones (iPhone 14, Pixel 6) to landscape and upside down in InputProbe or a tilt game. Face up, the readings, and the rate the guest asks for are already checked on both.
- [ ] Hardware keyboard input and importing photos from the host aren't supported.
- [ ] Joining or selecting a host Wi-Fi network from the guest isn't supported.
- [ ] No one has tested PortQuarry on an iPad yet.
- [ ] SpringBoard takes about 18 seconds to boot on the iPhone 14 without a saved session.
- [ ] Host graphics use OpenGL ES, not Metal.
