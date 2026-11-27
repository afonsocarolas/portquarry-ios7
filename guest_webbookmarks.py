"""Local reading-list subscriptions requested by the original iOS 6 Safari."""
import struct

from guest_installation import XPC_DICTIONARY, XPC_MAGIC, XPC_VERSION


BOOKMARKS_SERVICE = b'com.apple.WebBookmarks.webbookmarksd'
XPC_ARRAY = 0xE000
XPC_STRING = 0x9000


def padded_string(value):
    return value + bytes(4 - len(value) % 4)


def string(value):
    return struct.pack('<2I', XPC_STRING, len(value) + 1) + padded_string(value)


def collection(kind, items):
    data = b''.join(items)
    return struct.pack('<3I', kind, len(data) + 4, len(items)) + data


def subscription_message(selector):
    argument = collection(XPC_DICTIONARY, (
        padded_string(b'XPCArgumentValueKey') + string(b'xpc_value_self_proxy'),
        padded_string(b'XPCArgumentTypeKey') + string(b'@'),
    ))
    invocation = collection(XPC_DICTIONARY, (
        padded_string(b'XPCMessageSelectorNameKey') + string(selector),
        padded_string(b'XPCMessageArgumentsKey') + collection(XPC_ARRAY, (argument,)),
    ))
    return struct.pack('<2I', XPC_MAGIC, XPC_VERSION) + invocation


REGISTER = subscription_message(b'registerClientForReadingListUpdates:')
UNREGISTER = subscription_message(b'unregisterClientForReadingListUpdates:')


class GuestWebBookmarks:
    def __init__(self, port):
        self.port = port
        self.channels = {}
        self.readers = set()

    def request(self, channel, data, trace):
        if data == REGISTER:
            self.readers.add(channel)
            trace('WebBookmarks registered a reading-list listener')
        elif data == UNREGISTER:
            self.readers.discard(channel)
            trace('WebBookmarks removed a reading-list listener')
        else:
            return False
        return True

    def close_channel(self, channel):
        self.channels.pop(channel, None)
        self.readers.discard(channel)
