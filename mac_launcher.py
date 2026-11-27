"""Choose local firmware and launch the emulator from Finder."""
import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from tkinter import filedialog, messagebox, simpledialog, ttk
from zipfile import BadZipFile

from host_process import portquarry_command
from prepare_firmware import export_root


MODES = {'Settings': '--settings', 'Home Screen': '--configured', 'Local App': '--run-app'}


class Launcher:
    def __init__(self, root):
        self.root = root
        self.firmware = tk.StringVar()
        self.app = tk.StringVar()
        self.guest_option = tk.StringVar()
        self.mode = tk.StringVar(value='Settings')
        self.network = tk.BooleanVar()
        self.host_gles1 = tk.BooleanVar()
        self.status = tk.StringVar(value='Choose iPhone 4 GSM firmware.')
        self.log = None
        self.process = None
        self.session = None
        self.preparation = None
        root.title('PortQuarry')
        root.resizable(False, False)
        root.protocol('WM_DELETE_WINDOW', self.close)

        panel = ttk.Frame(root, padding=20)
        panel.grid()
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text='Firmware').grid(row=0, column=0, sticky='w')
        ttk.Entry(panel, textvariable=self.firmware, width=54).grid(row=1, column=0, columnspan=3, sticky='ew', pady=(4, 6))
        ttk.Button(panel, text='Disk Image…', command=lambda: self.choose_file(
            self.firmware, 'Firmware disk image', (('Disk image', '*.dmg'),),
        )).grid(row=2, column=0, sticky='w')
        ttk.Button(panel, text='Mounted Folder…', command=lambda: self.choose_folder(self.firmware)).grid(row=2, column=1)
        self.prepare_button = ttk.Button(panel, text='Prepare IPSW…', command=self.prepare)
        self.prepare_button.grid(row=2, column=2, sticky='e')

        ttk.Label(panel, text='Open').grid(row=3, column=0, sticky='w', pady=(16, 4))
        mode = ttk.Combobox(panel, textvariable=self.mode, values=tuple(MODES), state='readonly')
        mode.grid(row=4, column=0, columnspan=3, sticky='ew')
        mode.bind('<<ComboboxSelected>>', self.show_app)

        self.app_fields = ttk.Frame(panel)
        self.app_fields.columnconfigure(0, weight=1)
        ttk.Entry(self.app_fields, textvariable=self.app, width=54).grid(row=0, column=0, columnspan=2, sticky='ew')
        ttk.Button(self.app_fields, text='Choose IPA…', command=lambda: self.choose_file(
            self.app, 'iOS application', (('iOS application archive', '*.ipa'),),
        )).grid(row=1, column=0, sticky='w')
        ttk.Button(self.app_fields, text='Choose App Folder…', command=lambda: self.choose_folder(self.app)).grid(
            row=1, column=1, sticky='e')
        ttk.Label(self.app_fields, text='Guest environment (optional)').grid(row=2, column=0, sticky='w', pady=(7, 0))
        ttk.Entry(self.app_fields, textvariable=self.guest_option, width=54).grid(row=3, columnspan=2, sticky='ew')
        ttk.Checkbutton(self.app_fields, text='Experimental iOS 6 OpenGL ES 1', variable=self.host_gles1).grid(
            row=4, column=0, columnspan=2, sticky='w', pady=(7, 0))
        self.app_fields.grid(row=5, column=0, columnspan=3, sticky='ew', pady=(6, 0))
        self.show_app()

        ttk.Checkbutton(panel, text='Allow this session to use the Mac network', variable=self.network).grid(
            row=6, column=0, columnspan=3, sticky='w', pady=(14, 8))
        self.log_button = ttk.Button(panel, text='Show Log', state='disabled', command=self.show_log)
        self.log_button.grid(row=7, column=0, sticky='w')
        self.launch_button = ttk.Button(panel, text='Launch', command=self.launch)
        self.launch_button.grid(row=7, column=2, sticky='e')
        ttk.Label(panel, textvariable=self.status, wraplength=450).grid(
            row=8, column=0, columnspan=3, sticky='w', pady=(12, 0))

    def choose_file(self, target, title, filetypes):
        if path := filedialog.askopenfilename(parent=self.root, title=title, filetypes=filetypes):
            target.set(path)

    def choose_folder(self, target):
        if path := filedialog.askdirectory(parent=self.root, mustexist=True):
            target.set(path)

    def show_app(self, _event=None):
        if self.mode.get() == 'Local App':
            self.app_fields.grid()
        else:
            self.app_fields.grid_remove()
        if self.process is None and self.preparation is None:
            self.status.set('The iOS 6 Home Screen is experimental.' if self.mode.get() == 'Home Screen'
                            else 'Choose iPhone 4 GSM firmware.')

    def prepare(self):
        source = filedialog.askopenfilename(parent=self.root, title='Choose an iPhone 4 GSM restore IPSW',
                                            filetypes=(('Apple restore image', '*.ipsw'),))
        if not source:
            return
        encoded = simpledialog.askstring('Firmware Key', 'Enter the root filesystem key for this IPSW.',
                                         show='•', parent=self.root)
        if encoded is None:
            return
        try:
            key = bytes.fromhex(encoded)
            if len(key) != 36:
                raise ValueError
        except ValueError:
            messagebox.showerror('Invalid Key', 'The firmware key must contain 36 bytes in hexadecimal.',
                                 parent=self.root)
            return
        output = filedialog.asksaveasfilename(parent=self.root, title='Save Prepared Firmware',
                                              initialfile=Path(source).stem + '-root.dmg', defaultextension='.dmg',
                                              filetypes=(('Disk image', '*.dmg'),))
        if not output:
            return
        self.preparation = queue.Queue(maxsize=1)
        self.status.set('Preparing firmware…')
        self.prepare_button.state(['disabled'])
        self.launch_button.state(['disabled'])

        def work():
            try:
                export_root(Path(source), Path(output), key)
            except (OSError, ValueError, BadZipFile) as error:
                self.preparation.put((False, str(error)))
            else:
                self.preparation.put((True, output))

        threading.Thread(target=work).start()
        self.root.after(200, self.poll_preparation)

    def poll_preparation(self):
        try:
            success, result = self.preparation.get_nowait()
        except queue.Empty:
            self.root.after(200, self.poll_preparation)
            return
        self.preparation = None
        self.prepare_button.state(['!disabled'])
        self.launch_button.state(['!disabled'])
        if success:
            self.firmware.set(result)
            self.status.set('Firmware image ready.')
        else:
            self.status.set('Firmware preparation failed.')
            messagebox.showerror('Could Not Prepare Firmware', result, parent=self.root)

    def launch(self):
        if not self.firmware.get():
            self.status.set('Choose a firmware disk image or mounted folder.')
            return
        mode = MODES[self.mode.get()]
        options = [mode]
        if mode == '--run-app':
            if not self.app.get():
                self.status.set('Choose an IPA or app folder.')
                return
            options.append(self.app.get())
            if assignment := self.guest_option.get().strip():
                name, separator, _ = assignment.partition('=')
                if not separator or not name.isascii() or not name.isidentifier():
                    self.status.set('Enter the guest environment option as NAME=VALUE.')
                    return
                options.append(f'--guest-env={assignment}')
            if self.host_gles1.get():
                options.append('--host-gles1')
        if self.network.get():
            options.append('--network')

        try:
            logs = Path.home() / 'Library' / 'Logs' / 'PortQuarry'
            logs.mkdir(parents=True, exist_ok=True)
            session = TemporaryDirectory(prefix='portquarry-session-')
            with NamedTemporaryFile(dir=logs, prefix='session-', suffix='.log', delete=False) as log:
                self.log = log.name
                self.log_button.state(['!disabled'])
                try:
                    self.process = subprocess.Popen(portquarry_command(
                        'window', '--root', self.firmware.get(), '--frame',
                        str(Path(session.name) / 'frame.png'), *options,
                    ), stdout=log, stderr=subprocess.STDOUT)
                except OSError:
                    session.cleanup()
                    raise
            self.session = session
        except OSError as error:
            messagebox.showerror('Could Not Launch', str(error), parent=self.root)
            return
        self.launch_button.state(['disabled'])
        self.prepare_button.state(['disabled'])
        self.status.set('Session running.')
        self.root.after(300, self.poll_session)

    def poll_session(self):
        status = self.process.poll()
        if status is None:
            self.root.after(300, self.poll_session)
            return
        self.session.cleanup()
        self.session = self.process = None
        self.launch_button.state(['!disabled'])
        self.prepare_button.state(['!disabled'])
        self.status.set('Session ended.' if status == 0 else f'Session exited with status {status}. See the log.')

    def show_log(self):
        subprocess.Popen(['/usr/bin/open', self.log])

    def close(self):
        if self.preparation is not None:
            self.status.set('Wait for firmware preparation to finish.')
            return
        if self.process is not None and self.process.poll() is None:
            self.status.set('Close the simulator window before closing the launcher.')
            return
        self.root.destroy()


def main():
    root = tk.Tk()
    Launcher(root)
    root.mainloop()
