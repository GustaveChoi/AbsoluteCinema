"""Launch the shipped EXE and verify browser dispatch and real HTTP behavior."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from http.cookiejar import CookieJar
from urllib.request import Request, build_opener, HTTPCookieProcessor, ProxyHandler
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
evidence = root / 'test-evidence'
evidence.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(prefix='校园影院 test ') as temp:
    folder = Path(temp)
    executable = folder / '校园影院.exe'
    shutil.copy(root / 'dist/CampusCinema-Windows-x64.exe', executable)
    data = folder / '用户数据'
    process = subprocess.Popen([str(executable)], cwd=folder,
                               env={**os.environ, 'CAMPUS_CINEMA_DATA_DIR': str(data)})
    try:
        deadline = time.monotonic() + 90
        url = None
        while time.monotonic() < deadline:
            log = data / 'launcher.log'
            text = log.read_text(encoding='utf-8') if log.exists() else ''
            ready = [line[6:] for line in text.splitlines() if line.startswith('READY ')]
            if ready and 'BROWSER_REQUESTED ' in text:
                url = ready[-1].rstrip('/')
                break
            if process.poll() is not None:
                raise AssertionError(f'EXE exited: {process.returncode}\n{text}')
            time.sleep(0.5)
        assert url, 'EXE did not start and request the default browser in 90 seconds'

        # Verify the default browser received the URL, independently of app logs.
        browser_commands = ''
        for _ in range(30):
            browser_commands = subprocess.check_output([
                'powershell', '-NoProfile', '-Command',
                'Get-CimInstance Win32_Process | Where-Object { $_.Name -match "msedge|chrome|firefox" } | Select-Object Name,CommandLine | ConvertTo-Json'
            ], text=True, encoding='utf-8', errors='replace')
            if url in browser_commands:
                break
            time.sleep(1)
        (evidence / 'default-browser-processes.json').write_text(browser_commands, encoding='utf-8')
        assert url in browser_commands, 'Default browser process did not receive the cinema URL'

        client = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
        def request(path, payload=None):
            body = json.dumps(payload).encode() if payload is not None else None
            req = Request(url + path, data=body, headers={'Content-Type': 'application/json'})
            with client.open(req, timeout=120) as response:
                content = response.read()
                return json.loads(content) if response.headers.get_content_type() == 'application/json' else content

        assert b'Campus Cinema' in request('/')
        request('/api/student/register', {'username': 'windows-test', 'password': 'test-password'})
        catalog = request('/api/data')
        assert len(catalog['movies']) == 20
        assert request(f'/api/movie/poster?id={catalog["movies"][0]["id"]}').startswith(b'\xff\xd8')
        ticket = request('/api/book', {'screening': 1, 'seats': [1, 2]})
        request('/api/order', {'id': ticket['id'], 'status': 'paid'})
        assert [row['status'] for row in request('/api/orders')] == ['paid', 'paid']
        request('/api/admin/login', {'username': 'admin', 'password': '123456'})
        assert '模拟实验'.encode() in request('/admin')
        result = request('/api/experiment', {})
        assert len(result['queries']) == 18
        assert (data / 'results.json').exists()
        assert (data / 'cinema.db').exists()

        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(url, wait_until='networkidle')
            page.screenshot(path=str(evidence / 'student-login.png'), full_page=True)
            assert page.locator('input').count() >= 2
            page.goto(url + '/admin', wait_until='networkidle')
            page.screenshot(path=str(evidence / 'admin-login.png'), full_page=True)
            assert not errors, errors
            browser.close()
        # Close the real desktop window and wait for the one-file launcher too.
        subprocess.run(['powershell', '-NoProfile', '-Command',
                        'Get-Process | Where-Object { $_.Path -eq $env:CINEMA_TEST_EXE } | ForEach-Object { $_.CloseMainWindow() }'],
                       env={**os.environ, 'CINEMA_TEST_EXE': str(executable)}, check=True)
        process.wait(timeout=30)
        assert process.returncode == 0, process.returncode
        (evidence / 'result.json').write_text(json.dumps({
            'exe_started': True, 'default_browser_received_url': True,
            'registration_booking_payment': True, 'experiments': True,
            'browser_pages': True, 'unicode_path': True, 'window_close_exit': True
        }, indent=2), encoding='utf-8')
        print('PASS: actual Windows EXE, default browser URL, pages, booking, payment, experiments')
    finally:
        if process.poll() is None:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
            process.wait(timeout=20)
        # Windows may briefly retain executable handles after process exit.
        for attempt in range(30):
            try:
                executable.unlink(missing_ok=True)
                break
            except PermissionError:
                if attempt == 29:
                    raise
                time.sleep(0.5)
        if (data / 'launcher.log').exists():
            shutil.copy(data / 'launcher.log', evidence / 'launcher.log')
