"""Desktop entry point, built on Windows with PyInstaller."""
import logging
import os
from pathlib import Path
import sys
import threading
import tkinter as tk
from tkinter import messagebox
import urllib.request
import webbrowser


def main():
    data = Path(os.environ.get('CAMPUS_CINEMA_DATA_DIR') or
                Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'CampusCinema')
    data.mkdir(parents=True, exist_ok=True)
    os.environ['CAMPUS_CINEMA_DATA_DIR'] = str(data)
    # Windowed executables have no stdout/stderr. Keep diagnostics on disk.
    log = (data / 'launcher.log').open('a', encoding='utf-8', buffering=1)
    sys.stdout = sys.stderr = log
    logging.basicConfig(stream=log, level=logging.INFO, force=True)
    window = tk.Tk()
    window.title('Campus Cinema')
    window.geometry('540x190')
    status = tk.StringVar(value='正在启动校园影院…')
    tk.Label(window, textvariable=status, wraplength=510).pack(pady=18)
    server = None
    stop = threading.Event()

    def close():
        stop.set()
        if server is not None:
            server.shutdown()
            server.server_close()
        window.destroy()

    window.protocol('WM_DELETE_WINDOW', close)
    try:
        import app
        app.init()
        password = os.getenv('CINEMA_ADMIN_PASSWORD') or (app.ROOT / 'demo-password.txt').read_text(encoding='utf-8').strip()
        # Let Windows allocate a free port, including on repeated launches.
        server = app.CinemaServer(('0.0.0.0', 0), os.getenv('CINEMA_ADMIN_USER') or 'admin', password)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        threading.Thread(target=app.sweep_expired, args=(stop,), daemon=True).start()
        url = f'http://127.0.0.1:{server.server_port}/'
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with client.open(url, timeout=10) as response:
            if response.status != 200:
                raise RuntimeError('网页服务未就绪')
        print('READY ' + url, flush=True)

        def open_browser():
            try:
                if not webbrowser.open(url):
                    raise RuntimeError('系统未能打开默认浏览器，请手动打开上面的地址。')
                print('BROWSER_REQUESTED ' + url, flush=True)
            except Exception as error:
                logging.exception('Browser launch failed')
                messagebox.showwarning('浏览器启动失败', str(error))

        status.set(f'校园影院已启动：{url}\n关闭此窗口即可停止服务。')
        tk.Button(window, text='打开校园影院网页', command=open_browser).pack(pady=4)
        tk.Button(window, text='停止并退出', command=close).pack(pady=4)
        window.after(100, open_browser)
    except Exception as error:
        logging.exception('Startup failed')
        status.set(f'启动失败：{error}\n日志：{data / "launcher.log"}')
        messagebox.showerror('校园影院启动失败', status.get())
    window.mainloop()


if __name__ == '__main__':
    main()
