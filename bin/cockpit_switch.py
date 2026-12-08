#!/usr/bin/env python3
"""调用 cockpit-tools 本地 WebSocket 切换 Antigravity(Gemini) 账号。

用法: python cockpit_switch.py <account_id> [--launch]
依赖: websocket-client (已安装到用户目录)
"""
import json
import sys
import time

import websocket

WS_URL = "ws://127.0.0.1:19528"


def switch(account_id: str, launch: bool = False) -> dict:
    request_id = "gemini-profiles-%d" % int(time.time() * 1000)
    req = {
        "type": "request.switch_account",
        "request_id": request_id,
        "payload": {
            "account_id": account_id,
            "runtime_target": "antigravity",
            "launch_on_switch": launch,
        },
    }
    ws = websocket.create_connection(WS_URL, timeout=20, suppress_origin=True)
    try:
        ws.send(json.dumps(req))
        ws.settimeout(20)
        deadline = time.time() + 20
        events = []
        messages = []
        while time.time() < deadline:
            try:
                msg = json.loads(ws.recv())
            except websocket.WebSocketTimeoutException:
                break
            t = msg.get("type", "")
            payload = msg.get("payload", {})
            messages.append(msg)
            events.append(t)
            # 失败：cockpit 发 event.switch_error（无 request_id）
            if t == "event.switch_error":
                return {"ok": False, "raw": msg, "error": payload.get("message", "switch_error"), "events": events}
            # 显式响应（带 request_id）为最终结果
            if t in ("response.success", "response.error") and payload.get("request_id") == request_id:
                return {"ok": t == "response.success", "raw": msg, "error": payload.get("error"), "events": events}
            # 成功事件：当前账号已切换完成（cockpit 1.4.x 发 event.account_switched）
            if t in ("event.switch_success", "event.account_switched"):
                switched_id = payload.get("account_id")
                if switched_id and switched_id != account_id:
                    return {"ok": False, "raw": msg, "error": "switched to unexpected account: " + switched_id, "events": events}
                return {"ok": True, "raw": msg, "events": events, "messages": messages}
        return {"ok": False, "raw": None, "events": events, "error": "timeout", "messages": messages}
    finally:
        ws.close()


def main():
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "usage: cockpit_switch.py <account_id> [--launch]"}, ensure_ascii=False))
        sys.exit(2)
    launch = "--launch" in sys.argv[2:]
    result = switch(sys.argv[1], launch)
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
