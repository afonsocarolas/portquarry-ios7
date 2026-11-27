"""Application inventory for the original MobileInstallation clients."""
import plistlib
import struct
from pathlib import PurePosixPath


INSTALL_SERVICE = b'com.apple.mobile.installd'
INSTALL_MESSAGE = 0xac7450
INSTALL_XPC_CONNECT = 0x77303074  # 'w00t' in the guest's XPC connection code
INSTALL_XPC_MESSAGE = 0x10000000
XPC_OBJECT_HEADER = struct.Struct('<5I')
XPC_DATA_HEADER = struct.Struct('<2I')
XPC_MAGIC = 0x58504321
XPC_VERSION = 3
XPC_DICTIONARY = 0xF000
XPC_DATA = 0x8000
XPC_PROPERTY_LIST = b'ECF19A18-7AA6-4141-B4DC-A2E5123B2B5C' + bytes(4)
XPC_MAX_PLIST = 65_536


def installation_xpc_data(message):
    offset = XPC_OBJECT_HEADER.size
    minimum = offset + len(XPC_PROPERTY_LIST) + XPC_DATA_HEADER.size
    if not minimum <= len(message) <= minimum + XPC_MAX_PLIST:
        raise ValueError('invalid installation XPC message size')
    magic, version, obj, length, count = XPC_OBJECT_HEADER.unpack_from(message)
    if (magic, version, obj, length, count) != (XPC_MAGIC, XPC_VERSION, XPC_DICTIONARY, len(message) - 16, 1):
        raise ValueError('invalid installation XPC dictionary')
    if message[offset:offset + len(XPC_PROPERTY_LIST)] != XPC_PROPERTY_LIST:
        raise ValueError('unexpected installation XPC property')
    kind, size = XPC_DATA_HEADER.unpack_from(message, offset + len(XPC_PROPERTY_LIST))
    if kind != XPC_DATA or not size or minimum + ((size + 3) & -4) != len(message):
        raise ValueError('invalid installation XPC data')
    return message[minimum:minimum + size]


def installation_xpc_message(data):
    if not 0 < len(data) <= XPC_MAX_PLIST:
        raise ValueError('installation XPC property list is out of range')
    payload = XPC_PROPERTY_LIST + XPC_DATA_HEADER.pack(XPC_DATA, len(data))
    payload += data + bytes(-len(data) % 4)
    return XPC_OBJECT_HEADER.pack(XPC_MAGIC, XPC_VERSION, XPC_DICTIONARY, len(payload) + 4, 1) + payload


class GuestInstallation:
    def __init__(self, filesystem):
        self.filesystem = filesystem
        self.applications = None
        self.user_applications = {}
        self.channels = {}

    def install(self, app):
        if app.identifier in self.user_applications or app.identifier in self.system_applications():
            raise ValueError(f'duplicate app identifier {app.identifier}')
        container, bundle = self.filesystem.install_app(app)
        record = dict(app.info, Path=bundle, Container=container, ApplicationType='User')
        if (app.path / 'Settings.bundle').is_dir():
            record['HasSettingsBundle'] = True
        self.user_applications[app.identifier] = record

    def all_applications(self):
        return self.system_applications() | self.user_applications

    def may_launch(self, label, program):
        return any(
            label.startswith(f'UIKitApplication:{identifier}[')
            and program == f"{info['Path']}/{info['CFBundleExecutable']}"
            for identifier, info in self.user_applications.items()
        )

    def system_applications(self):
        if self.applications is None:
            self.applications = self.read_system_applications()
        return self.applications

    def read_system_applications(self):
        applications = {}
        for name, _ in self.filesystem.directory_entries('/Applications'):
            if not name.endswith('.app'):
                continue
            path = PurePosixPath('/Applications') / name
            try:
                guest_info = self.filesystem.path(str(path / 'Info.plist'))
                with guest_info.open('rb') as source:
                    info = plistlib.load(source)
            except (OSError, ValueError, plistlib.InvalidFileException):
                continue
            if not isinstance(info, dict):
                continue
            identifier = info.get('CFBundleIdentifier')
            executable = info.get('CFBundleExecutable')
            if (not isinstance(identifier, str) or not isinstance(executable, str)
                    or not executable or PurePosixPath(executable).name != executable):
                continue
            if not self.filesystem.path(str(path / executable)).is_file():
                continue
            record = dict(info, Path=str(path), ApplicationType='System')
            if isinstance(info.get('LSEnvironment'), dict):
                record['EnvironmentVariables'] = info['LSEnvironment']
            applications[identifier] = record
        return applications

    def reply(self, request, trace, *, xpc=False):
        command = request.get('Command')
        trace(f'MobileInstallation {command!r}')
        if command == 'SetCapabilities' and isinstance(request.get('Capabilities'), dict):
            return {'Status': 'Complete'}
        if command != 'Lookup':
            return {'Error': 'UnsupportedCommand'}
        applications = self.all_applications()
        options = request.get('ClientOptions', {})
        if not isinstance(options, dict):
            return {'Error': 'InvalidArgument'}
        if xpc:
            kind, attribute = options.get('ApplicationType'), options.get('Attribute')
            if ((kind is not None and not isinstance(kind, str))
                    or (attribute is not None and not isinstance(attribute, str))):
                return {'Error': 'InvalidArgument'}
            applications = {
                identifier: record for identifier, record in applications.items()
                if (kind in (None, 'Any', record['ApplicationType'])
                    and (attribute is None or record.get(attribute)))
            }
        fields = options.get('ReturnAttributes')
        if fields is None:
            result = applications
        elif not isinstance(fields, list) or not all(isinstance(field, str) for field in fields):
            return {'Error': 'InvalidArgument'}
        else:
            result = {identifier: {field: record[field] for field in fields if field in record}
                      for identifier, record in applications.items()}
        trace(f'MobileInstallation found {len(result)} installed applications')
        return {'Status': 'Complete', 'LookupResult': result}
