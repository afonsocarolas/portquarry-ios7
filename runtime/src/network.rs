use crate::bsd::{self, EINVAL, ENOTSUP};
use socket2::{Domain, Protocol, SockAddr, Socket, Type};
use std::io;
use std::mem::MaybeUninit;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, Shutdown, SocketAddr, SocketAddrV4, SocketAddrV6};
use std::os::fd::AsRawFd;

pub(crate) const AF_INET: u32 = 2;
pub(crate) const AF_INET6: u32 = 30;
pub(crate) const EAFNOSUPPORT: u32 = 47;
pub(crate) const ENOPROTOOPT: u32 = 42;
const SOL_SOCKET: u32 = 0xffff;
const SO_NOSIGPIPE: u32 = 0x1022;
const SO_NREAD: u32 = 0x1020;
const SO_ERROR: u32 = 0x1007;
pub(crate) const READABLE: u8 = 1;
pub(crate) const WRITABLE: u8 = 2;
pub(crate) const EXCEPTION: u8 = 4;

pub(crate) struct NetworkSocket {
    host: Socket,
    family: u32,
    no_sigpipe: bool,
}

impl NetworkSocket {
    pub(crate) fn new(family: u32, kind: u32, protocol: u32) -> Result<Self, u32> {
        let domain = match family {
            AF_INET => Domain::IPV4,
            AF_INET6 => Domain::IPV6,
            _ => return Err(EAFNOSUPPORT),
        };
        let (kind, protocol) = match (kind, protocol) {
            (1, 0 | 6) => (Type::STREAM, Protocol::TCP),
            (2, 0 | 17) => (Type::DGRAM, Protocol::UDP),
            (1 | 2, _) => return Err(43), // EPROTONOSUPPORT.
            _ => return Err(44),          // ESOCKTNOSUPPORT.
        };
        let host = Socket::new(domain, kind, Some(protocol)).map_err(socket_error)?;
        host.set_nonblocking(true).map_err(socket_error)?;
        #[cfg(target_vendor = "apple")]
        host.set_nosigpipe(true).map_err(socket_error)?;
        Ok(Self {
            host,
            family,
            no_sigpipe: false,
        })
    }

    pub(crate) fn connect(&self, raw: &[u8]) -> Result<u32, u32> {
        self.host
            .connect(&self.address(raw)?)
            .map_err(socket_error)?;
        Ok(0)
    }

    pub(crate) fn readiness(&self, directions: u8) -> Result<u8, u32> {
        let flags = [
            (READABLE, libc::POLLIN),
            (WRITABLE, libc::POLLOUT),
            (EXCEPTION, libc::POLLPRI),
        ];
        let events = flags
            .iter()
            .filter(|(bit, _)| directions & bit != 0)
            .fold(0, |events, (_, flag)| events | flag);
        let mut poll = libc::pollfd {
            fd: self.host.as_raw_fd(),
            events,
            revents: 0,
        };
        syscall_result(unsafe { libc::poll(&mut poll, 1, 0) })?;
        let alerts = libc::POLLHUP | libc::POLLERR;
        if poll.revents & alerts != 0 {
            poll.revents |= libc::POLLIN | libc::POLLOUT;
        }
        Ok(flags
            .into_iter()
            .filter(|(_, flag)| poll.revents & flag != 0)
            .fold(0, |ready, (bit, _)| ready | bit)
            & directions)
    }

    pub(crate) fn bind(&self, raw: &[u8]) -> Result<u32, u32> {
        let mut address = self.address(raw)?.as_socket().ok_or(EINVAL)?;
        if address.ip().is_unspecified() {
            let loopback = match address {
                SocketAddr::V4(_) => IpAddr::V4(Ipv4Addr::LOCALHOST),
                SocketAddr::V6(_) => IpAddr::V6(Ipv6Addr::LOCALHOST),
            };
            address.set_ip(loopback);
        }
        if !address.ip().is_loopback() {
            return Err(49); // EADDRNOTAVAIL. Guest listeners stay on the host loopback.
        }
        self.host.bind(&address.into()).map_err(socket_error)?;
        Ok(0)
    }

    pub(crate) fn local_address(&self) -> Result<Vec<u8>, u32> {
        let address = self.host.local_addr().map_err(socket_error)?;
        encode_address(&address)
    }

    pub(crate) fn peer_address(&self) -> Result<Vec<u8>, u32> {
        let address = self.host.peer_addr().map_err(socket_error)?;
        encode_address(&address)
    }

    pub(crate) fn receive(
        &self,
        buffer: &mut [MaybeUninit<u8>],
        flags: u32,
        peer: bool,
    ) -> Result<(usize, Vec<u8>), u32> {
        let flags = message_flags(flags)?;
        if peer {
            let (count, source) = self
                .host
                .recv_from_with_flags(buffer, flags)
                .map_err(socket_error)?;
            // Connected TCP sockets can omit the source on recvfrom.
            let source = source.as_socket().map_or_else(Vec::new, pack_address);
            Ok((count, source))
        } else {
            let count = self
                .host
                .recv_with_flags(buffer, flags)
                .map_err(socket_error)?;
            Ok((count, Vec::new()))
        }
    }

    pub(crate) fn send(
        &self,
        bytes: &[u8],
        flags: u32,
        destination: Option<&[u8]>,
    ) -> Result<u32, u32> {
        let flags = message_flags(flags)?;
        #[cfg(not(target_vendor = "apple"))]
        let flags = flags | libc::MSG_NOSIGNAL;
        let count = if let Some(destination) = destination {
            self.host
                .send_to_with_flags(bytes, &self.address(destination)?, flags)
        } else {
            self.host.send_with_flags(bytes, flags)
        };
        count.map(|length| length as u32).map_err(socket_error)
    }

    pub(crate) fn shutdown(&self, how: u32) -> Result<u32, u32> {
        let how = match how {
            0 => Shutdown::Read,
            1 => Shutdown::Write,
            2 => Shutdown::Both,
            _ => return Err(EINVAL),
        };
        self.host.shutdown(how).map_err(socket_error)?;
        Ok(0)
    }

    pub(crate) fn option(&mut self, level: u32, name: u32, value: Option<i32>) -> Result<i32, u32> {
        if (level, name) == (SOL_SOCKET, SO_NOSIGPIPE) {
            if let Some(value) = value {
                self.no_sigpipe = value != 0;
            }
            return Ok(i32::from(self.no_sigpipe));
        }
        if (level, name) == (SOL_SOCKET, SO_NREAD) {
            if value.is_some() {
                return Err(ENOPROTOOPT);
            }
            let mut waiting = 0i32;
            let result =
                unsafe { libc::ioctl(self.host.as_raw_fd(), libc::FIONREAD, &mut waiting) };
            return syscall_result(result).map(|()| waiting);
        }
        let (host_level, host_option) = socket_option(level, name).ok_or(ENOPROTOOPT)?;
        let fd = self.host.as_raw_fd();
        let size = size_of::<i32>() as libc::socklen_t;
        if let Some(value) = value {
            let status = unsafe {
                libc::setsockopt(fd, host_level, host_option, (&raw const value).cast(), size)
            };
            return syscall_result(status).map(|()| 0);
        }
        let mut result = 0i32;
        let mut length = size;
        let status = unsafe {
            libc::getsockopt(
                fd,
                host_level,
                host_option,
                (&raw mut result).cast(),
                &mut length,
            )
        };
        syscall_result(status)?;
        if (level, name) == (SOL_SOCKET, SO_ERROR) && result != 0 {
            result = socket_error(io::Error::from_raw_os_error(result)) as i32;
        }
        Ok(result)
    }

    fn address(&self, raw: &[u8]) -> Result<SockAddr, u32> {
        if raw.len() < 2 {
            return Err(EINVAL);
        }
        if u32::from(raw[1]) != self.family {
            return Err(EAFNOSUPPORT);
        }
        let address = match self.family {
            AF_INET if raw.len() >= 16 => {
                let port = u16::from_be_bytes(raw[2..4].try_into().unwrap());
                let ip = Ipv4Addr::from(<[u8; 4]>::try_from(&raw[4..8]).unwrap());
                SocketAddr::V4(SocketAddrV4::new(ip, port))
            }
            AF_INET6 if raw.len() >= 28 => {
                let port = u16::from_be_bytes(raw[2..4].try_into().unwrap());
                let flow = u32::from_be_bytes(raw[4..8].try_into().unwrap());
                if flow > 0xfffff {
                    return Err(EINVAL);
                }
                let ip = Ipv6Addr::from(<[u8; 16]>::try_from(&raw[8..24]).unwrap());
                let scope = u32::from_le_bytes(raw[24..28].try_into().unwrap());
                SocketAddr::V6(SocketAddrV6::new(ip, port, flow, scope))
            }
            _ => return Err(EINVAL),
        };
        Ok(address.into())
    }
}

fn encode_address(address: &SockAddr) -> Result<Vec<u8>, u32> {
    Ok(pack_address(address.as_socket().ok_or(EAFNOSUPPORT)?))
}

fn pack_address(address: SocketAddr) -> Vec<u8> {
    match address {
        SocketAddr::V4(address) => {
            let mut bytes = vec![0; 16];
            bytes[..2].copy_from_slice(&[16, AF_INET as u8]);
            bytes[2..4].copy_from_slice(&address.port().to_be_bytes());
            bytes[4..8].copy_from_slice(&address.ip().octets());
            bytes
        }
        SocketAddr::V6(address) => {
            let mut bytes = vec![0; 28];
            bytes[..2].copy_from_slice(&[28, AF_INET6 as u8]);
            bytes[2..4].copy_from_slice(&address.port().to_be_bytes());
            bytes[4..8].copy_from_slice(&address.flowinfo().to_be_bytes());
            bytes[8..24].copy_from_slice(&address.ip().octets());
            bytes[24..28].copy_from_slice(&address.scope_id().to_le_bytes());
            bytes
        }
    }
}

fn socket_option(level: u32, name: u32) -> Option<(i32, i32)> {
    let pair = match (level, name) {
        (SOL_SOCKET, 0x0004) => (libc::SOL_SOCKET, libc::SO_REUSEADDR),
        (SOL_SOCKET, 0x0008) => (libc::SOL_SOCKET, libc::SO_KEEPALIVE),
        (SOL_SOCKET, 0x0010) => (libc::SOL_SOCKET, libc::SO_DONTROUTE),
        (SOL_SOCKET, 0x0020) => (libc::SOL_SOCKET, libc::SO_BROADCAST),
        (SOL_SOCKET, 0x0100) => (libc::SOL_SOCKET, libc::SO_OOBINLINE),
        (SOL_SOCKET, 0x0200) => (libc::SOL_SOCKET, libc::SO_REUSEPORT),
        (SOL_SOCKET, 0x1001) => (libc::SOL_SOCKET, libc::SO_SNDBUF),
        (SOL_SOCKET, 0x1002) => (libc::SOL_SOCKET, libc::SO_RCVBUF),
        (SOL_SOCKET, 0x1003) => (libc::SOL_SOCKET, libc::SO_SNDLOWAT),
        (SOL_SOCKET, 0x1004) => (libc::SOL_SOCKET, libc::SO_RCVLOWAT),
        (SOL_SOCKET, SO_ERROR) => (libc::SOL_SOCKET, libc::SO_ERROR),
        (SOL_SOCKET, 0x1008) => (libc::SOL_SOCKET, libc::SO_TYPE),
        (0, 3) => (libc::IPPROTO_IP, libc::IP_TOS),
        (0, 4) => (libc::IPPROTO_IP, libc::IP_TTL),
        (6, 1) => (libc::IPPROTO_TCP, libc::TCP_NODELAY),
        (41, 4) => (libc::IPPROTO_IPV6, libc::IPV6_UNICAST_HOPS),
        (41, 27) => (libc::IPPROTO_IPV6, libc::IPV6_V6ONLY),
        _ => return None,
    };
    Some(pair)
}

fn message_flags(value: u32) -> Result<i32, u32> {
    if value & !0xff != 0 {
        return Err(ENOTSUP);
    }
    let mapping = [
        libc::MSG_OOB,
        libc::MSG_PEEK,
        libc::MSG_DONTROUTE,
        libc::MSG_EOR,
        libc::MSG_TRUNC,
        libc::MSG_CTRUNC,
        libc::MSG_WAITALL,
    ];
    Ok(mapping
        .into_iter()
        .enumerate()
        .filter(|(bit, _)| value & (1 << bit) != 0)
        .fold(0, |flags, (_, host)| flags | host))
}

fn syscall_result(result: i32) -> Result<(), u32> {
    if result < 0 {
        Err(socket_error(io::Error::last_os_error()))
    } else {
        Ok(())
    }
}

fn socket_error(error: io::Error) -> u32 {
    match error.raw_os_error() {
        Some(libc::EINPROGRESS) => 36,
        Some(libc::EALREADY) => 37,
        Some(libc::ENOTSOCK) => 38,
        Some(libc::EDESTADDRREQ) => 39,
        Some(libc::EMSGSIZE) => 40,
        Some(libc::ENOPROTOOPT) => 42,
        Some(libc::EOPNOTSUPP) => 45,
        Some(libc::EAFNOSUPPORT) => EAFNOSUPPORT,
        Some(libc::EADDRINUSE) => 48,
        Some(libc::EADDRNOTAVAIL) => 49,
        Some(libc::ENETDOWN) => 50,
        Some(libc::ENETUNREACH) => 51,
        Some(libc::ECONNABORTED) => 53,
        Some(libc::ECONNRESET) => 54,
        Some(libc::ENOBUFS) => 55,
        Some(libc::EISCONN) => 56,
        Some(libc::ENOTCONN) => 57,
        Some(libc::ETIMEDOUT) => 60,
        Some(libc::ECONNREFUSED) => 61,
        Some(libc::EHOSTUNREACH) => 65,
        Some(libc::EPIPE) => 32,
        _ => bsd::errno(error),
    }
}
