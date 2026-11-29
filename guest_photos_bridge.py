"""Relay the inline iOS 6 Photos Gatekeeper transport between stock guests."""

import os
import struct
from collections import deque
from dataclasses import dataclass
from threading import Event

from firmware_profile import IOS6
from guest_installation import XPC_CONNECT, XPC_DICTIONARY, XPC_MAGIC, XPC_MESSAGE, XPC_OBJECT_HEADER, XPC_VERSION
from guest_photo_privacy import ASSETSD_PATH, PHOTOS_PATH, PHOTOS_SERVICE, XPC_REPLY, guest_privacy_service


PHOTOS_IDENTIFIER = 'com.apple.mobileslideshow'
GATEKEEPER_SERVICE = b'com.apple.PersistentURLTranslator.Gatekeeper'
ASSETSD_SERVICES = (
    GATEKEEPER_SERVICE,
    b'com.apple.assetsd.changehub',
    b'com.apple.assetsd.keepDaemonAlive',
    b'com.apple.assetsd.messagingServer',
    b'com.apple.assetsd.notificationServer',
)

# Only the original inline XPC connection, message and send-once response are relayed.
_HEADER = struct.Struct('<5Ii')
_CONNECT = struct.Struct('<IIIHBBIIHBB')
_MACH_SEND = 1
_INVALID_DATA = 0x10000002
_INVALID_DEST = 0x10000003
_SEND_TIMED_OUT = 0x10000004
_INVALID_REPLY = 0x10000009
_SEND_ONCE_DIED = 71
_MAX_INLINE = 16 * 1024
_MAX_OUT_OF_LINE = 32 * 1024 * 1024
_MAX_CHANNELS = 16
_MAX_IN_FLIGHT = 64


@dataclass(frozen=True)
class _Port:
    name: int
    mailbox: object

    def live(self, runtime):
        return runtime.receive_rights.get(self.name) is self.mailbox


@dataclass(eq=False)
class _Channel:
    outgoing: _Port
    incoming: _Port
    request: _Port | None = None
    callback: _Port | None = None
    closed: bool = False


@dataclass(frozen=True)
class _Request:
    channel: _Channel
    body: bytes
    reply: _Port | None
    # True when the client sent the dictionary out of line, as libxpc does for a large one
    # (a photograph being saved); it then reaches assetsd out of line as well.
    out_of_line: bool = False
    # Memory entries that travel with the message: libxpc sends large data, such as the file
    # of a photograph, as a right to a memory entry beside the dictionary.
    entries: tuple = ()


@dataclass(frozen=True)
class _Delivery:
    port: _Port
    body: bytes | None
    callback: bool = False


def _inline_dictionary(body):
    if not XPC_OBJECT_HEADER.size <= len(body) <= _MAX_INLINE or len(body) % 4:
        return False
    magic, version, kind, length, count = XPC_OBJECT_HEADER.unpack_from(body)
    return (magic, version, kind, length) == (XPC_MAGIC, XPC_VERSION, XPC_DICTIONARY, len(body) - 16) and (
        count <= (len(body) - XPC_OBJECT_HEADER.size) // 8
    )


def _verify_image(runtime, image, path):
    process = path.encode('ascii') + b'\0'
    if (runtime.firmware != IOS6 or runtime.process_path != process
            or image.path.resolve() != runtime.guest_path(path).resolve()
            or guest_privacy_service(process, image.data) != PHOTOS_SERVICE):
        raise ValueError(f'the Photos bridge requires the original mounted iOS 6 executable {path}')


class GuestPhotosBridge:
    """A session-owned relay. A cooperative scheduler calls it on one host thread."""

    def __init__(self):
        self.ready = Event()
        self._photos = self._assetsd = None
        self._listener = None
        self._proxy = 0
        self._channels = {}
        self._outgoing = deque()
        self._waiting = {}
        self._delivery = deque()
        self._retired = []
        self._audit = {}
        self._closed = False

    def attach_assetsd(self, runtime, image):
        if self._assetsd is not None or self._closed:
            raise ValueError('assetsd is already attached or the Photos bridge is closed')
        _verify_image(runtime, image, ASSETSD_PATH)
        self._assetsd = runtime
        self._audit[runtime] = {}

    def attach_photos(self, runtime, image):
        if self._photos is not None or self._closed or not self.ready.is_set():
            raise ValueError('the Photos bridge requires a running native assetsd and one Photos client')
        _verify_image(runtime, image, os.fsdecode(runtime.process_path[:-1]))
        if runtime is self._assetsd or runtime.pid == self._assetsd.pid or GATEKEEPER_SERVICE in runtime.bootstrap_services:
            raise ValueError('Photos requires its own task and an unused Gatekeeper service name')
        self._photos = runtime
        self._audit[runtime] = {}
        self._proxy = runtime.allocate_port()
        runtime.bootstrap_services[GATEKEEPER_SERVICE] = self._proxy

    def send(self, runtime, data, options):
        """Handle a Photos bridge send, or return None for an unrelated destination."""
        if runtime is None or runtime is not self._photos or not options & _MACH_SEND or len(data) < _HEADER.size:
            return None
        bits, size, remote, local, voucher, message = _HEADER.unpack_from(data)
        body = data[_HEADER.size:]
        channel = self._channels.get(remote)
        if remote != self._proxy and channel is None:
            return None
        if self._closed or not runtime.send_rights[remote]:
            return _INVALID_DEST
        if size != len(data) or voucher:
            return _INVALID_DATA
        if len(self._outgoing) + len(self._waiting) + len(self._delivery) >= _MAX_IN_FLIGHT:
            return _SEND_TIMED_OUT
        if remote == self._proxy:
            if (bits, local, message) != (0x80000013, 0, XPC_CONNECT):
                return _INVALID_DATA
            return self._connect(runtime, body)
        if channel.closed or not channel.outgoing.live(runtime) or not channel.incoming.live(runtime):
            return _INVALID_DEST
        out_of_line, entries = False, ()
        if bits & 0x80000000:
            bits &= 0x7fffffff
            if len(body) == 16 and body[15] == 1:
                out_of_line, body = True, self._out_of_line_dictionary(runtime, body)
            else:
                body, entries = self._with_memory_entries(runtime, body)
            if body is None:
                return _INVALID_DATA
        if bits not in (0x13, 0x1513) or message != XPC_MESSAGE or not (out_of_line or _inline_dictionary(body)):
            return _INVALID_DATA
        reply = None
        if bits == 0x1513:
            if not local or local in runtime.transferred_receivers or local not in runtime.receive_rights:
                return _INVALID_REPLY
            reply = _Port(local, runtime.receive_rights[local])
        elif local:
            return _INVALID_REPLY
        for name in entries:  # the rights move with the message
            runtime.send_rights[name] -= 1
            if not runtime.send_rights[name]:
                runtime.memory_entry_bytes -= runtime.memory_entries.pop(name).length
        self._outgoing.append(_Request(channel, body, reply, out_of_line, tuple(entry for entry in entries.values())
                                       if entries else ()))
        return 0

    @staticmethod
    def _with_memory_entries(runtime, body):
        """Split a message into its dictionary and the memory entries whose send rights it moves."""
        if len(body) < 4:
            return None, ()
        count, = struct.unpack_from('<I', body)
        if not 1 <= count <= 8 or len(body) < 4 + 12 * count:
            return None, ()
        entries = {}
        for index in range(count):
            name, _, _, disposition, kind = struct.unpack_from('<IIHBB', body, 4 + 12 * index)
            entry = runtime.memory_entries.get(name)
            if kind or disposition != 17 or entry is None or name in entries or runtime.send_rights[name] < 1:
                return None, ()
            entries[name] = entry
        dictionary = body[4 + 12 * count:]
        return (dictionary, entries) if _inline_dictionary(dictionary) else (None, ())

    @staticmethod
    def _out_of_line_dictionary(runtime, body):
        """The dictionary of a message whose only descriptor is one region of out-of-line memory."""
        if len(body) != 16:
            return None
        count, address, size, deallocate, _copy, _pad, kind = struct.unpack('<3I4B', body)
        if count != 1 or kind != 1 or not XPC_OBJECT_HEADER.size <= size <= _MAX_OUT_OF_LINE or size % 4:
            return None
        try:
            data = bytes(runtime.cpu.mem_read(address, size))
        except Exception:  # noqa: BLE001 - an unmapped region is the guest's mistake
            return None
        magic, version, kind, length, _ = XPC_OBJECT_HEADER.unpack_from(data)
        # The region is whole pages; the dictionary says how much of it is used.
        if (magic, version, kind) != (XPC_MAGIC, XPC_VERSION, XPC_DICTIONARY) or not 4 <= length <= size - 16:
            return None
        return data

    def _connect(self, runtime, data):
        if len(data) != _CONNECT.size:
            return _INVALID_DATA
        _, outgoing, _, _, _, _, incoming, _, _, _, _ = _CONNECT.unpack(data)
        if outgoing in self._channels:
            return _INVALID_DATA
        if len(self._channels) >= _MAX_CHANNELS:
            return _SEND_TIMED_OUT
        status = runtime.open_xpc_channel(data, {})
        if status:
            return status
        channel = _Channel(_Port(outgoing, runtime.receive_rights[outgoing]),
                           _Port(incoming, runtime.receive_rights[incoming]))
        self._channels[outgoing] = channel
        self._outgoing.append(channel)
        return 0

    def pump(self, runtime):
        if runtime is None:
            return
        if runtime is self._assetsd:
            if not self._closed:
                self._pump_assetsd(runtime)
            self._release_retired(runtime)
        elif runtime is self._photos:
            self._deliver_photos(runtime)

    def _pump_assetsd(self, runtime):
        if not self.ready.is_set():
            ports = tuple(runtime.bootstrap_services.get(name, 0) for name in ASSETSD_SERVICES)
            if not all(name in runtime.receive_rights for name in ports) or len(set(ports)) != len(ports):
                return
            self._listener = _Port(ports[0], runtime.receive_rights[ports[0]])
            runtime.send_rights[self._listener.name] += 1
            self.ready.set()
            runtime.log('guest Photos relay: native assetsd services checked in')
        if not self._listener.live(runtime):
            self.close(runtime)
            return
        while self._outgoing:
            item = self._outgoing[0]
            channel = item if isinstance(item, _Channel) else item.channel
            destination = self._listener if isinstance(item, _Channel) else channel.request
            if (not channel.closed and destination is not None and destination.live(runtime)
                    and len(destination.mailbox.messages) >= destination.mailbox.queue_limit):
                break
            self._outgoing.popleft()
            if isinstance(item, _Channel):
                if not item.closed:
                    self._connect_assetsd(runtime, item)
            elif item.channel.closed:
                self._cancel(item.reply)
            else:
                self._send_assetsd(runtime, item)
        self._read_native_replies(runtime)
        self._read_native_callbacks()

    @staticmethod
    def _new_native_port(runtime):
        name = runtime.allocate_receive_right()
        return _Port(name, runtime.receive_rights[name])

    def _connect_assetsd(self, runtime, channel):
        channel.request = self._new_native_port(runtime)
        channel.callback = self._new_native_port(runtime)
        runtime.send_rights[channel.request.name] += 1
        if not runtime.send_rights[self._listener.name]:
            self._close_channel(channel)
            return
        data = _CONNECT.pack(2, channel.request.name, 0, 0, 16, 0, channel.callback.name, 0, 0, 20, 0)
        if self._send_native(runtime, self._listener, 0, 0x80000013, XPC_CONNECT, data):
            self._close_channel(channel)

    def _send_assetsd(self, runtime, item):
        if item.reply is not None and not item.reply.live(self._photos):
            return
        receiver = item.channel.request
        if receiver is None or not receiver.live(runtime):
            self._close_channel(item.channel)
            self._cancel(item.reply)
            return
        reply = self._new_native_port(runtime) if item.reply is not None else None
        bits, body = 0x1513 if reply else 0x13, item.body
        if item.out_of_line:
            # The receiver owns the region and releases it, as with any out-of-line memory.
            address = runtime.map_anonymous(len(body), 3)
            runtime.cpu.mem_write(address, body)
            bits |= 0x80000000
            body = struct.pack('<3I4B', 1, address, len(body), 1, 1, 0, 1)
        if item.entries:
            descriptors = b''
            for entry in item.entries:
                port = runtime.allocate_port()
                runtime.send_rights[port] = 1
                runtime.memory_entries[port] = entry
                runtime.memory_entry_bytes += entry.length
                descriptors += struct.pack('<IIHBB', port, 0, 0, 17, 0)
            bits |= 0x80000000
            body = struct.pack('<I', len(item.entries)) + descriptors + body
        status = self._send_native(runtime, receiver, reply.name if reply else 0, bits, XPC_MESSAGE, body)
        if reply is not None:
            if status:
                self._retired.append(reply)
                self._cancel(item.reply)
            else:
                self._waiting[reply.name] = (reply, item)

    def _send_native(self, runtime, destination, local, bits, identifier, body):
        header = _HEADER.pack(bits, _HEADER.size + len(body), destination.name, local, 0, identifier)
        status = runtime.send_local_mach(header + body, bits, destination.name, local, identifier, _MACH_SEND)
        if not status:
            self._tag(runtime, destination.mailbox.messages[-1][1], destination.name, self._photos.pid)
        return status

    def _read_native_replies(self, runtime):
        for name, (reply, item) in tuple(self._waiting.items()):
            if not reply.live(runtime):
                self._cancel(item.reply)
            elif reply.mailbox.messages:
                _, message, kernel = reply.mailbox.messages[0]
                runtime.dequeue_mach_message(reply.mailbox, message)
                body = message[_HEADER.size:]
                if (not kernel and len(message) >= _HEADER.size and
                        _HEADER.unpack_from(message) == (0x1200, len(message), 0, name, 0, XPC_REPLY)
                        and _inline_dictionary(body)):
                    self._delivery.append(_Delivery(item.reply, body))
                else:
                    self._cancel(item.reply)
                self._retired.append(reply)
            else:
                continue
            del self._waiting[name]

    def _read_native_callbacks(self):
        for channel in tuple(self._channels.values()):
            callback = channel.callback
            if channel.closed or callback is None or not callback.live(self._assetsd):
                continue
            while callback.mailbox.messages and len(self._delivery) < _MAX_IN_FLIGHT:
                _, message, kernel = callback.mailbox.messages[0]
                self._assetsd.dequeue_mach_message(callback.mailbox, message)
                body = message[_HEADER.size:]
                if (not kernel and len(message) >= _HEADER.size and
                        _HEADER.unpack_from(message) == (0x1100, len(message), 0, callback.name, 0, XPC_MESSAGE)
                        and _inline_dictionary(body)):
                    self._delivery.append(_Delivery(channel.incoming, body, callback=True))

    def _deliver_photos(self, runtime):
        for _ in range(len(self._delivery)):
            delivery = self._delivery.popleft()
            target = delivery.port
            if not target.live(runtime) or target.name in runtime.transferred_receivers:
                continue
            if len(target.mailbox.messages) >= target.mailbox.queue_limit:
                self._delivery.append(delivery)
                continue
            if delivery.body is None:
                header = _HEADER.pack(0x1200, _HEADER.size, 0, target.name, 0, _SEND_ONCE_DIED)
                runtime.enqueue_mach_message(target.mailbox, header, kernel=True)
            else:
                bits, identifier = (0x1100, XPC_MESSAGE) if delivery.callback else (0x1200, XPC_REPLY)
                data = _HEADER.pack(bits, _HEADER.size + len(delivery.body), 0, target.name, 0, identifier) + delivery.body
                runtime.enqueue_mach_message(target.mailbox, data)
                self._tag(runtime, data, target.name, self._assetsd.pid)

    def _tag(self, runtime, message, port, pid):
        self._audit[runtime][id(message)] = (message, port, pid)

    def sender_pid(self, runtime, message):
        entry = self._audit.get(runtime, {}).get(id(message))
        return entry[2] if entry is not None and entry[0] is message else None

    def forget_message(self, runtime, message):
        entries = self._audit.get(runtime)
        if entries is not None:
            entries.pop(id(message), None)

    def _cancel(self, port):
        if port is not None:
            self._delivery.append(_Delivery(port, None))

    def _close_channel(self, channel):
        if channel.closed:
            return
        channel.closed = True
        self._retired.extend(port for port in (channel.request, channel.callback) if port is not None)
        for name, (reply, item) in tuple(self._waiting.items()):
            if item.channel is channel:
                self._cancel(item.reply)
                self._retired.append(reply)
                del self._waiting[name]

    def _release_retired(self, runtime):
        retired, self._retired = self._retired, []
        for port in retired:
            if port.live(runtime):
                runtime.destroy_port(port.name)

    def port_closed(self, runtime, name):
        entries = self._audit.get(runtime, {})
        for identity, (_, port, _) in tuple(entries.items()):
            if port == name:
                del entries[identity]
        if runtime is self._photos:
            for key, channel in tuple(self._channels.items()):
                if name in (channel.outgoing.name, channel.incoming.name):
                    self._close_channel(channel)
                    del self._channels[key]
            for key, (reply, item) in tuple(self._waiting.items()):
                if item.reply.name == name:
                    self._retired.append(reply)
                    del self._waiting[key]
        elif runtime is self._assetsd:
            if self._listener is not None and self._listener.name == name:
                self.close(runtime)
            else:
                for channel in tuple(self._channels.values()):
                    if any(port is not None and port.name == name for port in (channel.request, channel.callback)):
                        self._close_channel(channel)

    def close(self, runtime):
        if runtime is None or (runtime is not self._photos and runtime is not self._assetsd):
            return
        self._closed = True
        self.ready.clear()
        for channel in self._channels.values():
            self._close_channel(channel)
        while self._outgoing:
            item = self._outgoing.popleft()
            if isinstance(item, _Request):
                self._cancel(item.reply)
        if runtime is self._photos:
            if runtime.bootstrap_services.get(GATEKEEPER_SERVICE) == self._proxy:
                del runtime.bootstrap_services[GATEKEEPER_SERVICE]
            runtime.send_rights.pop(self._proxy, None)
            self._delivery.clear()
        else:
            if self._listener is not None and self._listener.live(runtime):
                name = self._listener.name
                if runtime.send_rights[name]:
                    runtime.send_rights[name] -= 1
                    runtime.notify_no_senders(name)
            self._listener = None
            self._release_retired(runtime)
        self._audit.pop(runtime, None)
