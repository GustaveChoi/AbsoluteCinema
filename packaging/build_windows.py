"""Run on Windows; package the current source and assets, never user data."""
from pathlib import Path
import subprocess
import sys

if sys.platform != 'win32':
    raise SystemExit('Build this executable on Windows.')
root = Path(__file__).resolve().parents[1]
command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
           '--onefile', '--windowed', '--name', 'CampusCinema-Windows-x64',
           '--hidden-import', 'experiments']
for name in ('schema.sql', 'demo-password.txt', 'index.html', 'admin.html',
             'student_login.html', 'admin_login.html', 'cinema.css', 'posters'):
    command += ['--add-data', f'{root / name};{name if name == "posters" else "."}']
subprocess.run(command + [str(root / 'desktop.py')], cwd=root, check=True)
