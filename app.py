#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, sys, time, requests, subprocess
from datetime import datetime, timezone
from seleniumbase import sb_cdp

# 环境变量配置(可以直接私库在双引号里填写)
EMAIL         = os.environ.get("EMAIL") or ""           # 邮箱必填，登录和通知使用
PASSWORD      = os.environ.get("PASSWORD") or ""        # 登录密码，必须填写
TG_CHAT_ID    = os.environ.get("TG_CHAT_ID") or ""      # TG chat id,不填写不通知，需和bot token一起填写生效
TG_BOT_TOKEN  = os.environ.get("TG_BOT_TOKEN") or ""    # TG bot token
SERVER_ID     = os.environ.get("SERVER_ID") or ""       # 可选：指定服务器ID，留空自动进入第一个服务器
FORCE_RENEW   = os.environ.get("FORCE_RENEW", "false").lower() == "true"

BASE_URL = "https://dashboard.katabump.com"

if not (EMAIL and PASSWORD):
    print("ℹ️ 未配置 EMAIL 和 PASSWORD,脚本终止。")
    sys.exit(1)

# ---------- Telegram 通知 ----------
def send_telegram_message(message: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("⚠️ Telegram 未配置，跳过通知")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TG_CHAT_ID, "text": message}, timeout=10)
        print("✅ Telegram 通知已发送")
    except Exception as e:
        print(f"❌ Telegram 发送失败: {e}")

def send_telegram_photo(photo_path: str, caption: str = ""):
    if not TG_BOT_TOKEN or not TG_CHAT_ID or not os.path.exists(photo_path):
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendPhoto"
    try:
        with open(photo_path, "rb") as f:
            requests.post(
                url,
                data={"chat_id": TG_CHAT_ID, "caption": caption[:1024]},
                files={"photo": f},
                timeout=20,
            )
        print(f"📸 Telegram 调试截图已发送: {photo_path}")
    except Exception as e:
        print(f"❌ Telegram 截图发送失败: {e}")

def format_notification(status: str, extra: str = "", error: str = "", expiry_date: str = "") -> str:
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    if '@' in EMAIL:
        name, domain = EMAIL.split('@', 1)
        masked_email = f"{name[:2]}****{name[-2:]}@{domain}" if len(name) > 4 else f"{name}@{domain}"
    else:
        masked_email = EMAIL[:2] + '****'

    lines = [
        "🚀 KataBump 续期通知",
        "",
        f"{status}",
        f"👤 登录账户: {masked_email}",
    ]
    if expiry_date:
        lines.append(f"📅 到期时间: {expiry_date}")
    if extra:
        lines.append(extra)
    if error:
        lines.append(f"⚠️ 错误信息: {error}")
    lines.append(f"⏱️ 登录时间: {now}")
    return "\n".join(lines)

# ---------- Pure CDP 基础工具 ----------
def js(sb, script, default=None):
    expr = "(function(){ " + script + " })()"
    try:
        result = sb.evaluate(expr)
        return default if result is None else result
    except Exception:
        return default

def cdp_wait_ready(sb, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, "return document.readyState;", "") == "complete":
            return True
        time.sleep(0.5)
    return False

def cdp_find_selector(sb, selectors, timeout=12):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for sel in selectors:
            found = js(sb, f"""
                var el = document.querySelector({repr(sel)});
                if (!el) return false;
                var r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
            """, False)
            if found:
                return sel
        time.sleep(0.5)
    return None

def take_debug_screenshot(sb, filename: str):
    # 优先用 scrot -p 截取整个 X11 桌面（可显示窗口位置与鼠标指针）
    if os.name != "nt":
        for cmd in (["scrot", "-p", filename], ["scrot", filename]):
            try:
                r = subprocess.run(cmd, timeout=5, stderr=subprocess.DEVNULL)
                if r.returncode == 0 and os.path.exists(filename):
                    return True
            except Exception:
                pass
    try:
        sb.save_screenshot(filename)
        return os.path.exists(filename)
    except Exception:
        return False

def get_current_ip(proxy_server: str = "") -> str:
    proxies = {"http": proxy_server, "https": proxy_server} if proxy_server else None
    response = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=15)
    response.raise_for_status()
    return response.text.strip()

# ---------- Turnstile 验证（Pure CDP 模式） ----------
TURNSTILE_TOKEN_JS = """
try { if (window.turnstile && window.turnstile.getResponse) {
        var t = window.turnstile.getResponse(); if (t) return t; } } catch (e) {}
var el = document.querySelector('input[name="cf-turnstile-response"]');
return el ? (el.value || '') : '';
"""

def turnstile_token(sb, scope_selector="") -> str:
    if scope_selector:
        t = js(sb, f"""
            var sc = document.querySelector({repr(scope_selector)}) || document;
            var el = sc.querySelector('input[name="cf-turnstile-response"]');
            return el ? (el.value || '') : '';
        """, "")
        if isinstance(t, str) and len(t) > 10:
            return t
    t = js(sb, TURNSTILE_TOKEN_JS, "")
    return t if isinstance(t, str) else ""

def turnstile_exists(sb, scope_selector="") -> bool:
    return bool(js(sb, f"""
        var sc = {f'document.querySelector({repr(scope_selector)})' if scope_selector else 'document'};
        if (!sc) return false;
        return sc.querySelector('input[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile') !== null;
    """, False))

def diag_turnstile_dom(sb):
    snap = js(sb, """
        var out = [];
        var ifr = document.querySelectorAll('iframe');
        out.push('top-doc iframes: ' + ifr.length);
        for (var i = 0; i < ifr.length; i++) {
            var r = ifr[i].getBoundingClientRect();
            out.push('iframe w=' + Math.round(r.width) + ' h=' + Math.round(r.height) + ' src=' + (ifr[i].src || '').slice(0, 90));
        }
        var ts = document.querySelectorAll('[class*="turnstile"], [id*="turnstile"], input[name="cf-turnstile-response"]');
        out.push('turnstile-ish elements: ' + ts.length);
        for (var j = 0; j < ts.length; j++) {
            var rr = ts[j].getBoundingClientRect();
            var cls = (typeof ts[j].className === 'string') ? ts[j].className : (ts[j].getAttribute('class') || '');
            out.push(' - ' + ts[j].tagName + ' class=' + cls + ' w=' + Math.round(rr.width) + ' h=' + Math.round(rr.height) + ' x=' + Math.round(rr.x) + ' y=' + Math.round(rr.y));
        }
        out.push('window.turnstile=' + (typeof window.turnstile) + ' inner=' + window.innerWidth + 'x' + window.innerHeight + ' screenXY=' + window.screenX + ',' + window.screenY);
        return out.join('\\n');
    """, "")
    for line in str(snap).splitlines():
        print("   [diag] " + line)

def _xdotool_click(x: int, y: int):
    if os.name == "nt":
        return
    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", cls], capture_output=True, text=True, timeout=3)
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(["xdotool", "windowactivate", "--sync", wids[0]], timeout=3, stderr=subprocess.DEVNULL)
                time.sleep(0.2)
                break
        except Exception:
            pass
    try:
        subprocess.run(["xdotool", "mousemove", "--sync", str(x), str(y)], timeout=3, stderr=subprocess.DEVNULL)
        time.sleep(0.15)
        subprocess.run(["xdotool", "click", "1"], timeout=2, stderr=subprocess.DEVNULL)
    except Exception:
        os.system(f"xdotool mousemove {x} {y} click 1 2>/dev/null")

def _wait_turnstile_token(sb, scope_selector="", wait_sec=10) -> bool:
    deadline = time.time() + wait_sec
    while time.time() < deadline:
        if turnstile_token(sb, scope_selector):
            return True
        sb.sleep(1)
    return bool(turnstile_token(sb, scope_selector))

def _get_turnstile_screen_xy(sb, scope_selector=""):
    return js(sb, f"""
        var sc = {f'document.querySelector({repr(scope_selector)})' if scope_selector else 'document'};
        if (!sc) sc = document;
        var el = sc.querySelector('iframe[src*="challenges.cloudflare.com"]') || sc.querySelector('.cf-turnstile');
        if (!el) return null;
        el.scrollIntoView({{block: 'center', inline: 'center'}});
        var r = el.getBoundingClientRect();
        if (r.width < 50 || r.height < 20) return null;
        var left = r.width > 315 ? (r.x + (r.width - 300) / 2) : r.x;
        var vx = Math.round(left + 30);
        var vy = Math.round(r.y + r.height / 2);
        var sx = window.screenX || 0;
        var sy = window.screenY || 0;
        var bar = Math.max(0, (window.outerHeight || 0) - (window.innerHeight || 0));
        var side = Math.max(0, Math.round(((window.outerWidth || 0) - (window.innerWidth || 0)) / 2));
        return {{
            vx: vx, vy: vy, sx: sx, sy: sy, bar: bar, side: side,
            ax: vx + sx + side,
            ay: vy + sy + bar
        }};
    """)

def solve_turnstile_cdp(sb, scope_selector="", debug_img="debug_turnstile.png") -> bool:
    print("🛡️ 处理 Turnstile 验证 (Pure CDP Mode)...")
    try:
        import pyautogui
        print(f"🖥️ PyAutoGUI 就绪: 屏幕={pyautogui.size()}, 鼠标={pyautogui.position()}")
    except Exception as e:
        print(f"⚠️ PyAutoGUI 状态异常: {e}")

    if turnstile_token(sb, scope_selector):
        print("✅ Turnstile 已自动通过")
        return True

    target_sel = f"{scope_selector} .cf-turnstile".strip() if scope_selector else ".cf-turnstile"
    js(sb, f"""
        var el = document.querySelector({repr(target_sel)}) || document.querySelector('.cf-turnstile');
        if (el) el.scrollIntoView({{block: 'center', inline: 'center'}});
    """)
    sb.sleep(2)

    # 策略1：官方 gui_click_with_offset 直接点击 .cf-turnstile 左侧复选框 (30, 35)
    if hasattr(sb, "gui_click_with_offset"):
        print(f"🖱️ 第 1 次尝试: gui_click_with_offset('{target_sel}', 30, 35)...")
        try:
            sb.gui_click_with_offset(target_sel, 30, 35)
        except Exception as e:
            print(f"⚠️ gui_click_with_offset 异常: {e}")
        if _wait_turnstile_token(sb, scope_selector, 10):
            print("✅ Turnstile 已通过 (gui_click_with_offset)")
            return True

    # 策略2：官方 gui_click_captcha()
    if hasattr(sb, "gui_click_captcha"):
        print("🖱️ 第 2 次尝试: sb.gui_click_captcha()...")
        try:
            sb.gui_click_captcha()
        except Exception as e:
            print(f"⚠️ gui_click_captcha 异常: {e}")
        if _wait_turnstile_token(sb, scope_selector, 10):
            print("✅ Turnstile 已通过 (gui_click_captcha)")
            return True

    # 策略3：计算屏幕绝对坐标并用 xdotool 点击
    box = _get_turnstile_screen_xy(sb, scope_selector)
    if box:
        print(f"🖱️ 第 3 次尝试: xdotool 点击 ({box['ax']}, {box['ay']}) [视口=({box['vx']},{box['vy']}), 栏高={box['bar']}]")
        _xdotool_click(int(box["ax"]), int(box["ay"]))
        if _wait_turnstile_token(sb, scope_selector, 10):
            print("✅ Turnstile 已通过 (xdotool)")
            return True

    # 策略4：sb.solve_captcha() 兜底
    print("🖱️ 第 4 次尝试: sb.solve_captcha()...")
    try:
        sb.solve_captcha()
    except Exception as e:
        print(f"⚠️ solve_captcha 异常: {e}")
    if _wait_turnstile_token(sb, scope_selector, 10):
        print("✅ Turnstile 已通过 (solve_captcha)")
        return True

    print("❌ Turnstile 验证未通过，保存提交前桌面现场截图...")
    diag_turnstile_dom(sb)
    take_debug_screenshot(sb, debug_img)
    return False

# ---------- ALTCHA 验证 ----------
def _altcha_verified(sb) -> bool:
    return bool(js(sb, """
        var modal = document.querySelector('#renew-modal') || document;
        var inp = modal.querySelector('input[name="altcha"]');
        if (inp && inp.value && inp.value.length > 10) return true;
        var w = modal.querySelector('.altcha[data-state="verified"], altcha-widget[data-state="verified"]');
        if (w) return true;
        var widgets = modal.querySelectorAll('altcha-widget');
        for (var i = 0; i < widgets.length; i++) {
            if (widgets[i].shadowRoot) {
                var sw = widgets[i].shadowRoot.querySelector('.altcha[data-state="verified"], [data-state="verified"]');
                if (sw) return true;
            }
        }
        return false;
    """, False))

def handle_altcha(sb, timeout=25) -> bool:
    print("🛡️ 处理 ALTCHA 验证...")
    if _altcha_verified(sb):
        print("✅ ALTCHA 已通过")
        return True

    clicked = bool(js(sb, """
        function clickInRoot(root) {
            var cb = root.querySelector('.altcha input[type="checkbox"], input[type="checkbox"]');
            if (cb) { cb.click(); return true; }
            var all = root.querySelectorAll('*');
            for (var i = 0; i < all.length; i++) {
                if (all[i].shadowRoot && clickInRoot(all[i].shadowRoot)) return true;
            }
            return false;
        }
        var modal = document.querySelector('#renew-modal') || document;
        return clickInRoot(modal);
    """, False))

    if not clicked:
        print("❌ 未能找到或点击 ALTCHA 复选框")
        return False

    print("🖱️ 已点击 ALTCHA 复选框，等待 PoW 计算...")
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _altcha_verified(sb):
            print("✅ ALTCHA 验证已通过")
            return True
        time.sleep(1)

    print("⚠️ 等待 ALTCHA token 超时，尝试继续提交")
    return True

# ---------- KataBump 日期与提示提取 ----------
def get_katabump_expiry(sb) -> str:
    return js(sb, """
        var divs = document.querySelectorAll('div');
        for (var i = 0; i < divs.length; i++) {
            if ((divs[i].textContent || '').trim() === 'Expiry' && divs[i].nextElementSibling) {
                return (divs[i].nextElementSibling.textContent || '').trim();
            }
        }
        var m = (document.body.innerText || '').match(/Expiry\\s+([0-9]{4}-[0-9]{2}-[0-9]{2}[^\\n]*|[0-9]{1,2}\\/[0-9]{1,2}\\/[0-9]{4}[^\\n]*)/i);
        return m ? m[1].trim() : '';
    """, "")

def parse_expiry_days_left(expiry_str: str):
    if not expiry_str:
        return None
    clean_str = re.sub(r"\s+\d{1,2}:\d{2}(:\d{2})?.*$", "", expiry_str.strip())
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d %b %Y", "%d %B %Y", "%b %d, %Y"):
        try:
            dt = datetime.strptime(clean_str, fmt).date()
            today_utc = datetime.now(timezone.utc).date()
            return (dt - today_utc).days
        except ValueError:
            continue
    return None

def get_alert_text(sb, cls: str) -> str:
    return js(sb, f"""
        var el = document.querySelector({repr(cls)});
        if (!el) return '';
        var r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) return '';
        return (el.innerText || el.textContent || '').replace(/×/g, '').trim();
    """, "")

# ---------- 主流程 ----------
def main():
    print("#" * 25)
    print("   KataBump 自动续期")
    print("#" * 25)

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1080"
    HEADLESS = os.environ.get("HEADLESS", "false").lower() == "true"

    cdp_kwargs = {"locale": "en"}
    if HEADLESS:
        cdp_kwargs["headless"] = True
    if IS_PROXY:
        print(f"🔗 挂载代理: {PROXY_SERVER}")
        cdp_kwargs["proxy"] = PROXY_SERVER
    else:
        print("🍭 未使用代理，直连访问")

    try:
        ip = get_current_ip(PROXY_SERVER if IS_PROXY else "")
        print(f"📍 当前出口IP: {ip}")
    except Exception as e:
        print(f"⚠️ 获取出口 IP 失败: {e}")

    print("🚀 启动浏览器 (sb_cdp Pure CDP 模式，无 WebDriver)...")
    login_url = f"{BASE_URL}/auth/login"
    print(f"🌐 访问 {login_url}")
    sb = sb_cdp.Chrome(login_url, **cdp_kwargs)

    try:
        try:
            sb.maximize()
        except Exception:
            pass
        sb.sleep(4)
        cdp_wait_ready(sb)

        login_ok = False
        login_err = "账号密码登录失败"

        try:
            email_sel = cdp_find_selector(sb, ['input#email', 'input[name="email"]', 'input[type="email"]'])
            pwd_sel = cdp_find_selector(sb, ['input#password', 'input[name="password"]', 'input[type="password"]'])
            if not (email_sel and pwd_sel):
                raise RuntimeError("未找到邮箱或密码输入框")

            print("📧 填写邮箱...")
            sb.type(email_sel, EMAIL)
            sb.sleep(0.8)
            print("🔑 填写密码...")
            sb.type(pwd_sel, PASSWORD)
            sb.sleep(1.5)

            if turnstile_exists(sb):
                solve_turnstile_cdp(sb, debug_img="debug_turnstile.png")
            else:
                print("ℹ️ 未检测到 Turnstile")

            sb.sleep(1)
            submit_sel = cdp_find_selector(sb, ['button#submit', 'button[type="submit"]'])
            if not submit_sel:
                raise RuntimeError("未找到登录提交按钮")

            print("🖱️ 提交登录按钮")
            sb.click(submit_sel)
            sb.sleep(6)
            cdp_wait_ready(sb)

            current_url = js(sb, "return window.location.href;", "")
            current_title = js(sb, "return document.title;", "")
            print(f"📝 当前URL: {current_url}, Title: {current_title}")

            if "/dashboard" in current_url and "/auth/login" not in current_url:
                login_ok = True
                print("✅ 登录成功，已进入 Dashboard")
            else:
                err_alert = get_alert_text(sb, ".alert-danger")
                if err_alert:
                    login_err = err_alert
                elif "error=captcha" in current_url:
                    login_err = "Turnstile 验证码未通过 (error=captcha)"
                print(f"❌ 登录失败: {login_err}")
                if not os.path.exists("debug_turnstile.png"):
                    take_debug_screenshot(sb, "debug_turnstile.png")
        except Exception as e:
            login_err = f"{type(e).__name__}: {str(e)[:150]}"
            print(f"❌ 登录过程异常: {login_err}")
            take_debug_screenshot(sb, "debug_turnstile.png")

        if not login_ok:
            send_telegram_message(format_notification("❌ 登录失败", error=login_err))
            send_telegram_photo("debug_turnstile.png", caption="KataBump 提交前现场截图（含鼠标位置）")
            return

        # 2. 进入服务器详情页
        try:
            sb.sleep(2)
            if SERVER_ID:
                server_url = js(sb, f"""
                    var a = document.querySelector('a[href*={repr(SERVER_ID)}]');
                    return a ? a.href : '';
                """, "") or f"{BASE_URL}/servers/edit?id={SERVER_ID}"
            else:
                server_url = js(sb, """
                    var links = document.querySelectorAll('a');
                    for (var i = 0; i < links.length; i++) {
                        var txt = (links[i].textContent || '').trim();
                        if (txt === 'See' || (links[i].href || '').indexOf('/servers/edit') !== -1) {
                            return links[i].href;
                        }
                    }
                    return '';
                """, "")

            if not server_url:
                raise RuntimeError("未在 Dashboard 找到服务器跳转链接 (See)")

            print(f"🔍 进入服务器管理页: {server_url}")
            sb.open(server_url)
            sb.sleep(4)
            cdp_wait_ready(sb)
        except Exception as e:
            err = f"无法进入服务器管理页: {type(e).__name__}: {str(e)[:120]}"
            print(f"❌ {err}")
            send_telegram_message(format_notification("❌ 续期失败", error=err))
            return

        # 3. 提取到期日期
        current_expiry = get_katabump_expiry(sb)
        days_left = parse_expiry_days_left(current_expiry)
        if current_expiry:
            print(f"📅 当前到期日期: {current_expiry}" + (f" (距到期约 {days_left} 天)" if days_left is not None else ""))
        else:
            print("⚠️ 未能提取当前到期日期")

        if not FORCE_RENEW and days_left is not None and days_left >= 3:
            print(f"⏳ 距离到期还有约 {days_left} 天，暂不需要续期")
            send_telegram_message(
                format_notification(
                    "⏳ 未到续期时间",
                    extra=f"📆 距离到期约 {days_left} 天，跳过本次操作",
                    expiry_date=current_expiry
                )
            )
            print("🏁 脚本执行完毕")
            return

        # 4. 点击外部 Renew 按钮打开弹窗
        print("🔄 查找并点击 Renew 按钮...")
        clicked_renew = bool(js(sb, """
            var btns = document.querySelectorAll('button');
            for (var i = 0; i < btns.length; i++) {
                if (btns[i].closest('#renew-modal')) continue;
                var txt = (btns[i].textContent || '').trim();
                var r = btns[i].getBoundingClientRect();
                if (txt.indexOf('Renew') !== -1 && r.width > 0 && r.height > 0) {
                    btns[i].scrollIntoView({block: 'center'});
                    btns[i].click();
                    return true;
                }
            }
            return false;
        """, False))

        if not clicked_renew:
            print("ℹ️ 未找到可用的 Renew 按钮")
            send_telegram_message(
                format_notification(
                    "ℹ️ 未找到续期按钮",
                    extra="请手动登录面板检查服务器状态",
                    expiry_date=current_expiry or "（未获取到）"
                )
            )
            return

        modal_ready = False
        for _ in range(15):
            if js(sb, "var m=document.querySelector('#renew-modal'); return m && m.getBoundingClientRect().height > 0;", False):
                modal_ready = True
                break
            sb.sleep(1)

        if not modal_ready:
            send_telegram_message(
                format_notification("❌ 续期失败", error="未能打开续期弹窗 #renew-modal", expiry_date=current_expiry or "（未获取到）")
            )
            return

        sb.sleep(2)

        # 5. 处理弹窗内的验证码（自动兼容 Turnstile 和 ALTCHA）
        has_modal_turnstile = turnstile_exists(sb, "#renew-modal")
        has_modal_altcha = bool(js(sb, """
            var m = document.querySelector('#renew-modal') || document;
            return m.querySelector('.altcha, altcha-widget, input[name="altcha"]') !== null;
        """, False))

        if has_modal_turnstile:
            if not solve_turnstile_cdp(sb, scope_selector="#renew-modal", debug_img="debug_renew.png"):
                send_telegram_message(
                    format_notification("❌ 续期失败", error="弹窗 Turnstile 验证未通过", expiry_date=current_expiry or "（未获取到）")
                )
                send_telegram_photo("debug_renew.png", caption="KataBump 续期弹窗验证失败截图")
                return
        elif has_modal_altcha:
            if not handle_altcha(sb, timeout=25):
                send_telegram_message(
                    format_notification("❌ 续期失败", error="ALTCHA 验证未通过", expiry_date=current_expiry or "（未获取到）")
                )
                return
        else:
            print("ℹ️ 弹窗内未检测到验证码组件，尝试直接提交")

        # 6. 点击弹窗内确认续期按钮
        print("🖱️ 点击弹窗内确认续期按钮...")
        try:
            sb.click('#renew-modal button[type="submit"]')
        except Exception:
            js(sb, """
                var btn = document.querySelector('#renew-modal button[type="submit"]');
                if (btn) btn.click();
            """)

        sb.sleep(6)
        cdp_wait_ready(sb)

        # 7. 检查结果
        alert_danger = get_alert_text(sb, ".alert-danger")
        if alert_danger:
            lower_msg = alert_danger.lower()
            if any(k in lower_msg for k in ["can't renew", "cannot renew", "yet", "before", "cooldown", "already"]):
                print(f"⏳ 服务器返回提示(未到续期时间): {alert_danger}")
                send_telegram_message(
                    format_notification(
                        "⏳ 未到续期时间",
                        extra=f"💬 面板提示: {alert_danger}",
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )
            else:
                print(f"❌ 续期失败，面板报错: {alert_danger}")
                send_telegram_message(
                    format_notification(
                        "❌ 续期失败",
                        error=alert_danger,
                        expiry_date=current_expiry or "（未获取到）"
                    )
                )
            print("🏁 脚本执行完毕")
            return

        alert_success = get_alert_text(sb, ".alert-success")
        js(sb, "location.reload();")
        sb.sleep(4)
        cdp_wait_ready(sb)
        new_expiry = get_katabump_expiry(sb)

        if alert_success or (new_expiry and new_expiry != current_expiry):
            print(f"✅ 续期成功！原到期: {current_expiry} -> 新到期: {new_expiry}")
            send_telegram_message(
                format_notification(
                    "✅ 续期成功",
                    extra=f"💬 面板提示: {alert_success}" if alert_success else "到期时间已顺延",
                    expiry_date=new_expiry or current_expiry or "（未获取到）"
                )
            )
        else:
            print("⚠️ 续期结果未知，到期日期未变化，请手动检查")
            send_telegram_message(
                format_notification(
                    "⚠️ 续期结果未知",
                    extra="到期日期未检测到变化，请登录面板确认",
                    expiry_date=new_expiry or current_expiry or "（未获取到）"
                )
            )

        print("🏁 脚本执行完毕")
    finally:
        try:
            sb.quit()
        except Exception:
            pass

if __name__ == "__main__":
    main()
