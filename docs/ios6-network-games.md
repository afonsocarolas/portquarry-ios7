# iOS 6 Networking and Games

## Safari

Open the original Safari from the gear menu to browse the web. To browse from Safari's Home Screen icon, turn on **Guest network access** in the gear menu and restart the guest. The guest uses the host's network, and the original Wi-Fi settings show a virtual connection.

PortQuarry 0.2.4 loaded `https://example.com/` on an iPhone 14 and a Pixel 6. Website compatibility depends on the version of WebKit included with iOS 6. [Device tests and known limitations](compatibility.md)

## Games

Swipe left on the Home Screen to find [BuzzBee](../games/buzzbee/README.md), the included game. On iOS, choose **Your apps** in the gear menu to add your own unencrypted IPA compatible with iOS 6. [Import an app](ios-app.md#firmware-and-app-import)

```sh
make rust-buzzbee-smoke FIRMWARE_ROOT=/path/to/10A403/mount
make firmware-openal-test FIRMWARE_ROOT=/path/to/10A403/mount
```

The first command checks the original rendering and touch input. The second probes OpenAL playback with an ARM test program. See the [archived results](https://github.com/atomsprout/portquarry/tree/5ea6006/docs/ios6-network-games.md) for early tests of third-party apps.
