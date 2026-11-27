"""The lock-state query of a fresh virtual device with no passcode configured."""
import struct

from mobile_display import IOCall, IO_NOT_SUPPORTED, NDR


KEY_STORE_PATH = b'IOService:/IOResources/AppleKeyStore'


class GuestKeyStore:
    def call(self, body, trace):
        request = IOCall.parse(body)
        if request is not None and not request.scalars and not request.data:
            if request.selector == 0 and not request.scalars_out and not request.bytes_out:
                return request.reply()  # initialize the connection
            if request.selector == 17:
                trace('AppleKeyStore queried lock state of the fresh virtual device')
                # MobileKeyBag returns this state as unlocked with no passcode set.
                return request.reply((3,))
        return NDR + struct.pack('<I', IO_NOT_SUPPORTED)
