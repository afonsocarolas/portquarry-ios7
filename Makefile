PYTHON = uv run --script emulate.py
GUEST = build/abi-probe
ENTRY_FLAG ?= --stop-at-entry
GUEST_TIMEOUT ?= 20
FRAME_TIMEOUT ?= 240
FRAME ?= build/springboard.png
LOCK_FRAME ?= build/ios5-lock-screen.png
IOS6_BOOT_FRAME ?= build/ios6-boot-logo.png
SETTINGS_FRAME ?= build/ios5-settings.png
SETTINGS_INTERACTION_OUTPUT ?= build/ios6-settings-interaction
SETTINGS_WIFI_OUTPUT ?= build/ios6-settings-wifi
APP_FRAME ?= build/ios5-app.png
PACKAGE_VERSION ?= 0.2.4
NETWORK_FLAG = $(if $(filter 1,$(NETWORK)),--network)

# The ARMv7 interpreter in cpu/ replaces Unicorn wherever its Python front end comes first on the path.
INTERPRETER_PATH = $(CURDIR)/cpu/python$(if $(PYTHONPATH),:$(PYTHONPATH))
IOS_SIMULATOR ?= booted
PQ_IOS_NATIVE_ONLY ?= 1
IOS_PACKAGE ?= build/dist/PortQuarry-$(PACKAGE_VERSION)-iOS-arm64-unsigned.ipa
ANDROID_PACKAGE ?= build/dist/PortQuarry-$(PACKAGE_VERSION)-Android-arm64.apk
ANDROID_VERSION_CODE ?= 20005

.PHONY: cpu cpu-test test-interpreter ios-python ios-simulator ios-ipa ios-device-check release
cpu:
	cd cpu && cargo build --release

cpu-test:
	cd cpu && cargo test --release

.PHONY: rust-runtime-smoke
rust-runtime-smoke: $(GUEST) build/workqueue-probe
	cargo test --manifest-path runtime/Cargo.toml --release
	cargo run --manifest-path runtime/Cargo.toml --release -- run $(GUEST)
	cargo run --manifest-path runtime/Cargo.toml --release -- run build/workqueue-probe

.PHONY: rust-memory-entry-smoke
rust-memory-entry-smoke: build/memory-entry-probe
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the iPhone 4 GSM iOS 6.0 firmware root" >&2; exit 2; }
	cargo run --locked --manifest-path runtime/Cargo.toml --release -- run-firmware \
		--image $< "$(FIRMWARE_ROOT)" /usr/bin/memory-entry-probe

build/memory-entry-probe: guest/memory-entry-probe.c guest/link/libSystem-vm.tbd | build
	xcrun clang -target armv7-apple-ios6.0 -isysroot /var/empty -marm -O2 -ffreestanding \
		-fno-stack-protector -nostdlib -Wno-incompatible-sysroot $^ -o $@

.PHONY: rust-firmware-entry-smoke rust-firmware-render-smoke rust-window-server-smoke rust-settings-touch-smoke
rust-firmware-entry-smoke:
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the iPhone 4 GSM iOS 6.0 firmware root" >&2; exit 2; }
	cargo build --locked --manifest-path runtime/Cargo.toml --release
	@set -e; for guest in /sbin/launchd /usr/libexec/backboardd \
		/Applications/Preferences.app/Preferences /System/Library/CoreServices/SpringBoard.app/SpringBoard; do \
		printf '%s\n' "$$guest"; \
		runtime/target/release/portquarry-runtime run-firmware --stop-at-entry "$(FIRMWARE_ROOT)" "$$guest"; \
	done

rust-firmware-render-smoke: build/graphics-probe build/check-frame
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the iPhone 4 GSM iOS 6.0 firmware root" >&2; exit 2; }
	cargo build --locked --manifest-path runtime/Cargo.toml --release
	runtime/target/release/portquarry-runtime run-firmware --image $< "$(FIRMWARE_ROOT)" \
		/usr/bin/graphics-probe > build/rust-coregraphics.ppm
	build/check-frame build/rust-coregraphics.ppm

rust-window-server-smoke:
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the iPhone 4 GSM iOS 6.0 firmware root" >&2; exit 2; }
	cargo build --locked --manifest-path runtime/Cargo.toml --release
	runtime/target/release/portquarry-runtime run-firmware --stop-at-window-server "$(FIRMWARE_ROOT)" \
		/Applications/Preferences.app/Preferences -RegisterForSystemEvents YES
	runtime/target/release/portquarry-runtime run-firmware --stop-at-window-server "$(FIRMWARE_ROOT)" \
		/System/Library/CoreServices/SpringBoard.app/SpringBoard

rust-settings-touch-smoke: build/check-frame
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the iPhone 4 GSM iOS 6.0 firmware root" >&2; exit 2; }
	cargo build --locked --manifest-path runtime/Cargo.toml --release
	runtime/target/release/portquarry-runtime run-firmware --capture-uikit-frame build/rust-prefs-tap.ppm \
		--tap 118 363 "$(FIRMWARE_ROOT)" /Applications/Preferences.app/Preferences -RegisterForSystemEvents YES
	build/check-frame --settings-tap build/rust-prefs-tap.ppm

test-interpreter: cpu
	PYTHONPATH="$(INTERPRETER_PATH)" uv run python tests/check_second_core.py
	PYTHONPATH="$(INTERPRETER_PATH)" $(MAKE) test

ios-python:
	ios/scripts/fetch-python.sh

IOS_RUNTIME_PREREQUISITES = $(if $(filter 1,$(PQ_IOS_NATIVE_ONLY)),,ios-python)

# IOS_ENVIRONMENT passes PQ_NAME=value pairs to the app, e.g. PQ_FIRMWARE_ROOT and PQ_AUTORUN.
ios-simulator: $(IOS_RUNTIME_PREREQUISITES)
	PQ_IOS_NATIVE_ONLY="$(PQ_IOS_NATIVE_ONLY)" ios/scripts/run-simulator.sh "$(IOS_SIMULATOR)" $(IOS_ENVIRONMENT)

# Scripted scenarios on a connected device that has the app and a firmware installed.
ios-device-check:
	@test -n "$(IOS_DEVICE)" || { echo "Set IOS_DEVICE to the device UDID" >&2; exit 2; }
	ios/scripts/device-check.sh "$(IOS_DEVICE)" build/ios-device-check

ios-ipa: $(IOS_RUNTIME_PREREQUISITES)
	PQ_IOS_NATIVE_ONLY="$(PQ_IOS_NATIVE_ONLY)" IOS_MARKETING_VERSION="$(PACKAGE_VERSION)" ios/scripts/build-ipa.sh "$(IOS_PACKAGE)"

# The package with bundled firmware is for people who hold that firmware; do not publish it openly.
IOS_FIRMWARE_ARCHIVE ?= artifacts/firmware/ios6/ios6-root.tar.zst
IOS_PACKAGE_WITH_IOS6 ?= build/dist/PortQuarry-$(PACKAGE_VERSION)-iOS-arm64-unsigned-with-ios6.ipa

.PHONY: ios-ipa-with-ios6
ios-ipa-with-ios6: $(IOS_RUNTIME_PREREQUISITES)
	@test -f "$(IOS_FIRMWARE_ARCHIVE)" || { echo "Pack the firmware first with the pack-ios-firmware Rust tool. See docs/ios-app.md." >&2; exit 2; }
	PQ_IOS_NATIVE_ONLY="$(PQ_IOS_NATIVE_ONLY)" IOS_MARKETING_VERSION="$(PACKAGE_VERSION)" ios/scripts/build-ipa.sh "$(IOS_PACKAGE_WITH_IOS6)" "$(IOS_FIRMWARE_ARCHIVE)"

# Release packages use the same version on both platforms.
.PHONY: android-release-apk
android-release-apk:
	bash android/build-apk.sh "$(ANDROID_PACKAGE)" "$(PACKAGE_VERSION)" "$(ANDROID_VERSION_CODE)"

release: ios-ipa android-release-apk
	@ls -1 "$(IOS_PACKAGE)" "$(ANDROID_PACKAGE)"

# The same package with the iOS 6 firmware inside, for people who hold that firmware.
.PHONY: release-with-ios6
release-with-ios6: ios-ipa-with-ios6
	@ls -1 "$(IOS_PACKAGE_WITH_IOS6)"

.PHONY: demo launchd backboardd settings-entry springboard springboard-render-smoke springboard-first-frame springboard-boot springboard-ios6-boot springboard-ios6-first-frame springboard-lock-screen
demo: $(GUEST)
	$(PYTHON) --trace $(GUEST)

launchd: GUEST_PATH = /sbin/launchd
backboardd: GUEST_PATH = /usr/libexec/backboardd
settings-entry: GUEST_PATH = /Applications/Preferences.app/Preferences
springboard springboard-render-smoke springboard-first-frame springboard-boot springboard-ios6-boot springboard-ios6-first-frame springboard-lock-screen: GUEST_PATH = /System/Library/CoreServices/SpringBoard.app/SpringBoard
springboard-render-smoke: ENTRY_FLAG = --stop-on-receive 40001 com.apple.CoreAnimation.render-server
springboard-first-frame: ENTRY_FLAG = --stop-on-frame --frame "$(FRAME)"
springboard-boot: ENTRY_FLAG = --stop-on-notify com.apple.springboard.bootedcleanly
springboard-ios6-boot: ENTRY_FLAG = --configured --stop-on-notify com.apple.springboard.bootedcleanly
springboard-ios6-first-frame: ENTRY_FLAG = --configured --stop-on-frame --frame "$(IOS6_BOOT_FRAME)"
springboard-lock-screen: ENTRY_FLAG = --configured --stop-on-frame --frame "$(LOCK_FRAME)"
springboard-first-frame springboard-boot springboard-ios6-boot springboard-ios6-first-frame springboard-lock-screen: GUEST_TIMEOUT = $(FRAME_TIMEOUT)
springboard-first-frame springboard-ios6-first-frame springboard-lock-screen: | build

launchd backboardd settings-entry springboard springboard-render-smoke springboard-first-frame springboard-boot springboard-ios6-boot springboard-ios6-first-frame springboard-lock-screen:
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iPhone 4 GSM firmware" >&2; exit 2; }
	$(PYTHON) --trace --limit 120000000 --timeout $(GUEST_TIMEOUT) $(ENTRY_FLAG) --root "$(FIRMWARE_ROOT)" \
		--argv0 "$(GUEST_PATH)" --dyld "$(FIRMWARE_ROOT)/usr/lib/dyld" "$(FIRMWARE_ROOT)$(GUEST_PATH)"

build:
	mkdir -p $@

build/abi-probe.o: guest/abi-probe.s | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -c $< -o $@

$(GUEST): build/abi-probe.o
	xcrun ld -arch armv7 -static -ios_version_min 5.0 -e _start $< -o $@

.PHONY: firmware-smoke firmware-ios6-smoke springboard-ios6-home safari-http-smoke render
.PHONY: firmware-photos-persistence-smoke
firmware-photos-persistence-smoke:
	uv run --with unicorn==2.1.4 python tests/check_photos_persistence.py --root "$(FIRMWARE_ROOT)" --output build/ios6-photos-persistence

.PHONY: rust-photos-smoke
rust-photos-smoke:
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the iPhone 4 GSM iOS 6.0 firmware root" >&2; exit 2; }
	cargo run --locked --manifest-path runtime/Cargo.toml --release --example photos-smoke -- \
		"$(FIRMWARE_ROOT)" build/rust-photos

.PHONY: firmware-wifi-persistence-smoke
firmware-wifi-persistence-smoke:
	uv run --script tests/check_wifi_power_persistence.py --root "$(FIRMWARE_ROOT)" --output build/ios6-wifi-persistence

.PHONY: firmware-flappy-score-persistence
firmware-flappy-score-persistence:
	uv run --with unicorn==2.1.4 python tests/check_flappy_score_persistence.py --root "$(FIRMWARE_ROOT)" --app "$(APP)" --output build/ios6-flappy-score-persistence
firmware-smoke: launchd springboard springboard-render-smoke render springboard-first-frame springboard-boot springboard-lock-screen settings-first-frame firmware-dns-test firmware-trust-test
firmware-ios6-smoke: SETTINGS_FRAME = build/ios6-settings.png
firmware-ios6-smoke: launchd backboardd springboard settings-entry springboard-ios6-boot springboard-ios6-first-frame springboard-ios6-home render firmware-dns-test firmware-trust-test settings-first-frame settings-interaction-smoke settings-wifi-smoke firmware-gles1-test firmware-gles2-test safari-http-smoke home-session-smoke hibernation-smoke native-spans-check camera-smoke buzzbee-smoke notes-smoke
	uv run python tests/check_boot_logo.py "$(IOS6_BOOT_FRAME)"
	uv run python tests/check_settings_frame.py "$(SETTINGS_FRAME)"

springboard-ios6-home:
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	uv run --script tests/check_springboard_home.py --root "$(FIRMWARE_ROOT)" --output build/ios6-springboard-home

safari-http-smoke:
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	uv run --script tests/check_safari_http.py --root "$(FIRMWARE_ROOT)"

.PHONY: settings-first-frame settings-interaction-smoke settings-wifi-smoke
settings-first-frame: | build
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iPhone 4 GSM firmware" >&2; exit 2; }
	uv run --script system_app.py --root "$(FIRMWARE_ROOT)" --timeout $(FRAME_TIMEOUT) \
		--frame "$(SETTINGS_FRAME)" --stop-on-frame

settings-interaction-smoke: | build
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	uv run --script tests/check_settings_interactions.py --root "$(FIRMWARE_ROOT)" --output "$(SETTINGS_INTERACTION_OUTPUT)"

# The original Notes adds and saves a note.
.PHONY: notes-smoke
notes-smoke: | build
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	cargo run --locked --manifest-path runtime/Cargo.toml --release --example notes-smoke -- \
		"$(FIRMWARE_ROOT)" build/rust-notes

# BuzzBee, the game that comes with PortQuarry: built from source, then played in the guest.
.PHONY: buzzbee buzzbee-smoke
buzzbee: | build
	games/buzzbee/build.sh build/BuzzBee.ipa

.PHONY: rust-buzzbee-smoke
rust-buzzbee-smoke: buzzbee
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	mkdir -p build/rust-buzzbee
	unzip -qo build/BuzzBee.ipa -d build/rust-buzzbee
	cargo run --locked --manifest-path runtime/Cargo.toml --release --example buzzbee-smoke -- \
		"$(FIRMWARE_ROOT)" build/rust-buzzbee/Payload/BuzzBee.app build/rust-buzzbee

.PHONY: rust-springboard-smoke
rust-springboard-smoke:
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the extracted iPhone3,1 10A403 firmware" >&2; exit 2; }
	cargo run --locked --manifest-path runtime/Cargo.toml --release --example springboard-smoke -- \
		"$(FIRMWARE_ROOT)" build/rust-springboard

buzzbee-smoke: cpu | build
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	PYTHONPATH="$(INTERPRETER_PATH)" uv run python tests/check_buzzbee.py --root "$(FIRMWARE_ROOT)"

# Every guest in one process, as in the iOS app. Runs on the interpreter.
# One process saves SpringBoard, another goes on with it.
hibernation-smoke: cpu | build
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	PYTHONPATH="$(INTERPRETER_PATH):tests" uv run python tests/check_hibernation.py --root "$(FIRMWARE_ROOT)"

home-session-smoke: cpu | build
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	PYTHONPATH="$(INTERPRETER_PATH)" uv run python tests/check_home_session.py --root "$(FIRMWARE_ROOT)" --output build/ios6-home-session

# The interpreter's native span routines against the original QuartzCore code.
native-spans-check: cpu
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	PYTHONPATH="$(INTERPRETER_PATH)" uv run python tests/check_native_spans.py --root "$(FIRMWARE_ROOT)"

# The original Camera saves a picture through the original assetsd.
.PHONY: camera-smoke rust-camera-smoke
rust-camera-smoke: camera-smoke
camera-smoke: | build
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the iPhone 4 GSM iOS 6.0 firmware root" >&2; exit 2; }
	cargo run --locked --manifest-path runtime/Cargo.toml --release --example camera-smoke -- \
		"$(FIRMWARE_ROOT)" build/rust-camera

settings-wifi-smoke: | build
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	uv run --script tests/check_settings_wifi.py --root "$(FIRMWARE_ROOT)" --output "$(SETTINGS_WIFI_OUTPUT)"

.PHONY: app-first-frame check-app-input
check-app-input:
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 5.0 image" >&2; exit 2; }
	@test -n "$(APP)" || { echo "Set APP to a local iOS application or IPA" >&2; exit 2; }

app-first-frame: check-app-input | build
	uv run --script system_app.py --root "$(FIRMWARE_ROOT)" --timeout $(FRAME_TIMEOUT) \
		--frame "$(APP_FRAME)" --app "$(APP)" --stop-on-frame $(NETWORK_FLAG)

render: build/graphics-probe build/check-frame
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iPhone 4 GSM firmware" >&2; exit 2; }
	@set -e; frame=$$(mktemp build/coregraphics.XXXXXX); \
		trap 'rm -f "$$frame" "$$frame.png"' EXIT; \
		$(PYTHON) --trace --limit 120000000 --root "$(FIRMWARE_ROOT)" \
			--argv0 /usr/bin/graphics-probe --dyld "$(FIRMWARE_ROOT)/usr/lib/dyld" $< > "$$frame"; \
		build/check-frame "$$frame"; \
		sips -s format png "$$frame" -o "$$frame.png"; \
		mv "$$frame.png" build/coregraphics.png

build/check-frame: tests/check_frame.rs | build
	rustc --edition=2021 -O $< -o $@

build/graphics-probe: build/graphics.o build/graphics-traps.o guest/link/CoreGraphics.tbd guest/link/libSystem.B.tbd
	xcrun ld -arch armv7 -ios_version_min 5.0 -bind_at_load -e _start $^ -o $@

.PHONY: firmware-gles1-test firmware-gles2-test
firmware-gles1-test: build/gles1-probe
firmware-gles2-test: build/gles2-probe
firmware-gles1-test firmware-gles2-test:
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	$(PYTHON) --host-gles --timeout 20 --limit 120000000 --root "$(FIRMWARE_ROOT)" \
		--argv0 /usr/bin/$(notdir $<) --dyld "$(FIRMWARE_ROOT)/usr/lib/dyld" $<

build/gles%-probe: build/gles%-probe.o build/graphics-traps.o guest/link/OpenGLES.tbd guest/link/libobjc.A.tbd guest/link/libSystem.B.tbd
	xcrun ld -arch armv7 -ios_version_min 6.0 -bind_at_load -e _start $^ -o $@

build/gles%-probe.o: guest/gles%-probe.m | build
	xcrun clang -target armv7-apple-ios6.0 -isysroot / -marm -O2 -ffreestanding -fno-stack-protector -c $< -o $@

build/graphics.o: guest/graphics.c | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -marm -O2 -ffreestanding -fno-stack-protector -c $< -o $@

build/graphics-traps.o: guest/graphics-traps.s | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -c $< -o $@

.PHONY: firmware-openal-test
firmware-openal-test: build/openal-probe
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	cargo build --locked --manifest-path runtime/Cargo.toml --release
	runtime/target/release/portquarry-runtime run-firmware --openal --image $< "$(FIRMWARE_ROOT)" \
		/usr/bin/openal-probe

build/openal-probe: build/openal-probe.o build/graphics-traps.o guest/link/OpenAL.tbd guest/link/libSystem.B.tbd
	xcrun ld -arch armv7 -ios_version_min 6.0 -bind_at_load -e _start $^ -o $@

build/openal-probe.o: guest/openal-probe.c | build
	xcrun clang -target armv7-apple-ios6.0 -isysroot / -marm -O2 -ffreestanding -fno-stack-protector -c $< -o $@

.PHONY: firmware-audioqueue-test
firmware-audioqueue-test: build/audioqueue-probe
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 6.0 image" >&2; exit 2; }
	$(PYTHON) --trace --host-audioqueue --timeout 20 --limit 120000000 --root "$(FIRMWARE_ROOT)" \
		--argv0 /usr/bin/audioqueue-probe --dyld "$(FIRMWARE_ROOT)/usr/lib/dyld" $<

build/audioqueue-probe: build/audioqueue-probe.o build/graphics-traps.o guest/link/AudioToolbox-queue.tbd guest/link/CoreFoundation-queue.tbd guest/link/libSystem.B.tbd
	xcrun ld -arch armv7 -ios_version_min 6.0 -bind_at_load -e _start $^ -o $@

build/audioqueue-probe.o: guest/audioqueue-probe.c | build
	xcrun clang -target armv7-apple-ios6.0 -isysroot / -marm -O2 -ffreestanding -fno-stack-protector -c $< -o $@

.PHONY: test
test: demo build/workqueue-probe build/runtime-probe network-test
	$(PYTHON) --trace build/workqueue-probe
	$(PYTHON) --trace build/runtime-probe
	uv run python tests/check_event_queue.py
	uv run python tests/check_lockdown.py
	uv run python tests/check_guest_socket.py
	uv run python tests/check_guest_files.py
	uv run python tests/check_guest_persistent_volume.py
	uv run --with unicorn==2.1.4 python tests/check_guest_shared_volume.py
	uv run --with unicorn==2.1.4 python tests/check_guest_stat.py
	uv run --with unicorn==2.1.4 python tests/check_getattrlist.py
	uv run --with unicorn==2.1.4 python tests/check_kernel_calls.py
	uv run --with unicorn==2.1.4 python tests/check_guest_vm_remap.py
	uv run python tests/check_guest_app_bundle.py
	uv run python tests/check_guest_plist15.py
	uv run --with unicorn==2.1.4 python tests/check_guest_photo_privacy.py
	uv run --with unicorn==2.1.4 python tests/check_guest_photos_bridge.py
	uv run --with unicorn==2.1.4 python tests/check_guest_render_callbacks.py
	uv run --with unicorn==2.1.4 python tests/check_guest_workspace.py
	uv run python tests/check_mobile_display.py
	uv run --with unicorn==2.1.4 python tests/check_guest_battery.py
	uv run --with unicorn==2.1.4 python tests/check_guest_brightness.py
	uv run --with unicorn==2.1.4 python tests/check_guest_wallpaper_bridge.py
	uv run --with unicorn==2.1.4 python tests/check_guest_status_bar.py
	uv run --with unicorn==2.1.4 python tests/check_guest_wifi_scan.py
	uv run --with unicorn==2.1.4 python tests/check_guest_configd.py
	uv run python tests/check_guest_notify.py
	uv run python tests/check_guest_interfaces.py
	uv run python tests/check_firmware_setup.py

build/workqueue-probe: build/workqueue-probe.o
	xcrun ld -arch armv7 -static -ios_version_min 5.0 -e _start $< -o $@

build/workqueue-probe.o: guest/workqueue-probe.s | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -c $< -o $@

build/runtime-probe: build/runtime-probe.o build/runtime-probe-traps.o build/graphics-traps.o
	xcrun ld -arch armv7 -static -ios_version_min 5.0 -e _start $^ -o $@

build/runtime-probe.o: guest/runtime-probe.c | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -marm -O2 -ffreestanding -fno-stack-protector -c $< -o $@

build/runtime-probe-traps.o: guest/runtime-probe-traps.s | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -c $< -o $@

.PHONY: network-test
network-test: build/network-probe
	uv run --with unicorn==2.1.4 python tests/check_network.py $<

.PHONY: android-apk
android-apk:
	bash android/build-apk.sh

build/network-probe: build/network-probe.o build/network-traps.o
	xcrun ld -arch armv7 -static -ios_version_min 5.0 -e _start $^ -o $@

build/network-probe.o: guest/network-probe.c | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -marm -O2 -ffreestanding -fno-stack-protector -c $< -o $@

build/network-traps.o: guest/network-traps.s | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -c $< -o $@

DNS_HOST ?= example.com
.PHONY: firmware-dns-test
firmware-dns-test: build/dns-probe
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iPhone 4 GSM firmware" >&2; exit 2; }
	uv run --with unicorn==2.1.4 python tests/check_firmware_dns.py "$(FIRMWARE_ROOT)" "$<" "$(DNS_HOST)"

build/dns-probe: build/dns-probe.o build/network-traps.o guest/link/libSystem-dns.tbd
	xcrun ld -arch armv7 -ios_version_min 5.0 -bind_at_load -e _start $^ -o $@

build/dns-probe.o: guest/dns-probe.c | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -marm -O2 -ffreestanding -fno-stack-protector -c $< -o $@

.PHONY: firmware-trust-test
firmware-trust-test: build/trust-probe
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iPhone 4 GSM firmware" >&2; exit 2; }
	uv run --with unicorn==2.1.4 python tests/check_firmware_trust.py "$(FIRMWARE_ROOT)" "$<"

build/trust-probe: build/trust-probe.o build/network-traps.o guest/link/libSystem.B.tbd guest/link/CoreFoundation-trust.tbd guest/link/Security.tbd
	xcrun ld -arch armv7 -ios_version_min 5.0 -bind_at_load -e _start $^ -o $@

build/trust-probe.o: guest/trust-probe.c | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -marm -O2 -ffreestanding -fno-stack-protector -c $< -o $@
