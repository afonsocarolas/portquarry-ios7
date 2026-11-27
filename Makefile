PYTHON = uv run --script emulate.py
GUEST = build/abi-probe
ENTRY_FLAG ?= --stop-at-entry

.PHONY: demo launchd springboard
demo: $(GUEST)
	$(PYTHON) --trace $(GUEST)

launchd: GUEST_PATH = /sbin/launchd
springboard: GUEST_PATH = /System/Library/CoreServices/SpringBoard.app/SpringBoard

launchd springboard:
	@test -n "$(FIRMWARE_ROOT)" || { echo "Set FIRMWARE_ROOT to the mounted iOS 5.0 image" >&2; exit 2; }
	$(PYTHON) --trace --limit 120000000 $(ENTRY_FLAG) --root "$(FIRMWARE_ROOT)" \
		--argv0 "$(GUEST_PATH)" --dyld "$(FIRMWARE_ROOT)/usr/lib/dyld" "$(FIRMWARE_ROOT)$(GUEST_PATH)"

build:
	mkdir -p $@

build/abi-probe.o: guest/abi-probe.s | build
	xcrun clang -target armv7-apple-ios5.0 -isysroot / -c $< -o $@

$(GUEST): build/abi-probe.o
	xcrun ld -arch armv7 -static -ios_version_min 5.0 -e _start $< -o $@
