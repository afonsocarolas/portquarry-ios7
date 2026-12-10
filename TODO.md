# TODO

## Bugs

- [ ] [#39](https://github.com/atomsprout/portquarry/issues/39): with 0.5.22, two fingers take turns instead of working together. In Minecraft PE, walking stops while the other finger looks around. A real iOS 6 hand event lists every finger that is down, but PortQuarry sends only the fingers that moved, so a held finger is missing from the other finger's events.

## Waiting on others

- [ ] Test two-finger input on the Pixel 6 in Minecraft PE: hold the D-pad with one finger and drag to look with another. adb can't inject two fingers at once, so the 0.5.22 multi-touch change was only tested with one finger on Android.
- [ ] [#36](https://github.com/atomsprout/portquarry/issues/36): entity lighting in Minecraft PE 0.8.0 and later. Waiting for a retest on 0.5.22, plus the log line that lists the untranslated OpenGL ES functions.
- [ ] [#2](https://github.com/atomsprout/portquarry/issues/2): slow on the iPhone 16 Pro Max. Waiting for a retest on the latest release.

## Next release

- [ ] Investigate Android transitions within the original iOS 6 Settings app. Opening General and going back currently jump between pages. Verify forward and back navigation on Pixel 6 and check for added input or rendering delays.

## Known gaps

See [docs/compatibility.md](docs/compatibility.md) for details.

- [ ] Calendar and Reminders can't add entries, because the calendar daemon `calaccessd` isn't running.
- [ ] Photos shows a new Camera photo as black, though the saved JPEG is valid.
- [ ] Camera has no video recording, flash, or camera switching.
- [ ] Mail's account form doesn't bring up the keyboard.
- [ ] Rotation, the accelerometer, and the gyroscope aren't supported. The display stays in portrait.
- [ ] Hardware keyboard input and importing photos from the host aren't supported.
- [ ] Joining or selecting a host Wi-Fi network from the guest isn't supported.
- [ ] No one has tested PortQuarry on an iPad yet.
- [ ] SpringBoard takes about 18 seconds to boot on the iPhone 14 without a saved session.
- [ ] Host graphics use OpenGL ES, not Metal.
