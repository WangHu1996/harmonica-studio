"""用 Windows WebView2 承载本地工作台，窗口关闭时一并停止本地服务。"""

import json
from pathlib import Path
import sys
import threading


def show_window(server, studio, url):
    """返回 False 时由调用方使用原有的浏览器入口。"""
    try:
        import webview
        from webview.guilib import initialize
    except ImportError as exc:
        print(f"独立窗口需要 pywebview，将使用浏览器：{exc}", file=sys.stderr)
        return False
    try:
        # pywebview 在运行库缺失时会回退到不支持本项目界面的旧浏览器控件。
        if initialize("edgechromium").renderer != "edgechromium":
            raise RuntimeError("未找到 Microsoft Edge WebView2 Runtime")
    except (ImportError, OSError, RuntimeError, webview.WebViewException) as exc:
        print(f"无法初始化独立窗口，将使用浏览器：{exc}", file=sys.stderr)
        return False

    webview.settings["ALLOW_DOWNLOADS"] = True
    window = webview.create_window("口琴工作台 · Harmonica Studio", url, width=1160, height=820, min_size=(640, 480))
    service = threading.Thread(target=server.serve_forever, name="studio-http", daemon=True)
    server_stopped = threading.Event()
    closing = threading.Lock()

    def request_close():
        try:
            with studio.lock:
                studio.idle()
                if studio.picker_lock.locked():
                    raise ValueError("请先完成路径选择或取消。")
            if window.events.loaded.is_set():
                editor = window.run_js("typeof dirty === 'function' ? {busy, dirty: !!baseline && dirty()} : null")
                if editor and editor["busy"]:
                    raise ValueError("请等待校准页保存或导出完成。")
                if editor and editor["dirty"] and not window.create_confirmation_dialog(
                        "关闭工作台", "还有未保存的校准修改。仍要关闭吗？"):
                    return
            with studio.lock:
                studio.prepare_shutdown()
            server.shutdown()
        except ValueError as exc:
            window.run_js(f"alert({json.dumps(str(exc))})")
        finally:
            closing.release()

    def on_closing():
        if server_stopped.is_set():
            return True
        # 关闭事件在 GUI 线程触发。另起线程读取页面状态，避免阻塞 WebView2 的事件循环。
        if closing.acquire(blocking=False):
            threading.Thread(target=request_close, daemon=True).start()
        return False

    def close_after_service():
        service.join()
        server_stopped.set()
        if window.events.shown.is_set() and not window.events.closed.is_set():
            window.destroy()

    window.events.closing += on_closing
    service.start()
    try:
        icon = Path(__file__).parent / "static" / "harmonica.ico"
        webview.start(close_after_service, gui="edgechromium", icon=str(icon))
    except (OSError, RuntimeError, webview.WebViewException) as exc:
        if window.events.shown.is_set():
            raise
        print(f"无法启动独立窗口，将使用浏览器：{exc}", file=sys.stderr)
        return False
    finally:
        if service.is_alive():
            server.shutdown()
        service.join()
    return True
