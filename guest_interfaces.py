"""Routing-socket interface list for the guest's getifaddrs()."""
import socket
import struct

RTM_VERSION = 5
RTM_NEWADDR = 0xc
RTM_IFINFO = 0xe
RTA_NETMASK, RTA_IFP, RTA_IFA, RTA_BRD = 0x4, 0x10, 0x20, 0x80
AF_INET, AF_LINK = 2, 18
IFF_UP, IFF_BROADCAST, IFF_LOOPBACK, IFF_RUNNING, IFF_SIMPLEX, IFF_MULTICAST = 0x1, 0x2, 0x8, 0x40, 0x800, 0x8000
IFT_ETHER, IFT_LOOP = 0x6, 0x18
# Matches the service that the virtual configd publishes for the host route.
VIRTUAL_ADDRESS, VIRTUAL_NETMASK, VIRTUAL_BROADCAST = '192.0.2.2', '255.255.255.0', '192.0.2.255'
VIRTUAL_HARDWARE_ADDRESS = bytes.fromhex('02504f525451')


def padded(data):
    return data + bytes(-len(data) % 4)


def link_address(index, name, kind, hardware=b''):
    body = struct.pack('<BBHBBBB', 0, AF_LINK, index, kind, len(name), len(hardware), 0) + name + hardware
    body += bytes(max(0, 20 - len(body)))
    return padded(bytes((len(body),)) + body[1:])


def inet_address(address):
    return struct.pack('<BBH4s8x', 16, AF_INET, 0, socket.inet_aton(address))


def interface(index, name, kind, flags, mtu, hardware=b''):
    # struct if_data for 32-bit Darwin: eight bytes, sixteen counters, a timeval and four words.
    data = struct.pack('<8B', kind, 0, 0, len(hardware), 14 if hardware else 0, 0, 0, 0)
    data += struct.pack('<16I', mtu, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0) + bytes(8) + bytes(16)
    link = link_address(index, name, kind, hardware)
    length = 16 + len(data) + len(link)
    return struct.pack('<HBBiiHH', length, RTM_VERSION, RTM_IFINFO, RTA_IFP, flags, index, 0) + data + link


def address(index, flags, netmask, local, broadcast):
    sockaddrs = inet_address(netmask) + inet_address(local) + inet_address(broadcast)
    length = 20 + len(sockaddrs)
    header = struct.pack('<HBBiiHHi', length, RTM_VERSION, RTM_NEWADDR, RTA_NETMASK | RTA_IFA | RTA_BRD, flags, index, 0, 0)
    return header + sockaddrs


def interface_list(online, family=0):
    """Build the NET_RT_IFLIST reply: the loopback, plus the virtual Wi-Fi interface when online."""
    loopback = IFF_UP | IFF_LOOPBACK | IFF_RUNNING | IFF_MULTICAST
    result = interface(1, b'lo0', IFT_LOOP, loopback, 16384)
    if family in (0, AF_INET):
        result += address(1, loopback, '255.0.0.0', '127.0.0.1', '127.0.0.1')
    ethernet = IFF_BROADCAST | IFF_SIMPLEX | IFF_MULTICAST | (IFF_UP | IFF_RUNNING if online else 0)
    result += interface(2, b'en0', IFT_ETHER, ethernet, 1500, VIRTUAL_HARDWARE_ADDRESS)
    if online and family in (0, AF_INET):
        result += address(2, ethernet, VIRTUAL_NETMASK, VIRTUAL_ADDRESS, VIRTUAL_BROADCAST)
    return result
