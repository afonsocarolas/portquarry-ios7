"""Read-only system application inventory for the iOS 5 installation client."""
import plistlib
from pathlib import PurePosixPath


INSTALL_SERVICE = b'com.apple.mobile.installd'
INSTALL_MESSAGE = 0xac7450


class GuestInstallation:
    def __init__(self, filesystem):
        self.filesystem = filesystem
        self.applications = None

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

    def reply(self, request, trace):
        command = request.get('Command')
        trace(f'MobileInstallation {command!r}')
        if command == 'SetCapabilities' and isinstance(request.get('Capabilities'), dict):
            return {'Status': 'Complete'}
        if command != 'Lookup':
            return {'Error': 'UnsupportedCommand'}
        applications = self.system_applications()
        options = request.get('ClientOptions', {})
        if not isinstance(options, dict):
            return {'Error': 'InvalidArgument'}
        fields = options.get('ReturnAttributes')
        if fields is None:
            result = applications
        elif not isinstance(fields, list) or not all(isinstance(field, str) for field in fields):
            return {'Error': 'InvalidArgument'}
        else:
            result = {identifier: {field: record[field] for field in fields if field in record}
                      for identifier, record in applications.items()}
        trace(f'MobileInstallation found {len(result)} firmware applications')
        return {'Status': 'Complete', 'LookupResult': result}
