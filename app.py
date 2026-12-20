#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, sys, time, random, requests, subprocess, ctypes
from datetime import datetime, timezone, timedelta
from seleniumbase import SB

# 环境变量配置(可以直接私库在双引号里填写)
EMAIL         = os.environ.get("EMAIL") or ""           # 邮箱必填，登录和通知使用
PASSWORD      = os.environ.get("PASSWORD") or ""        # 登录密码，必须填写
TG_CHAT_ID    = os.environ.get("TG_CHAT_ID") or ""      # TG chat id,不填写不通知，需和bot token一起填写生效
TG_BOT_TOKEN  = os.environ.get("TG_BOT_TOKEN") or ""    # TG bot token
SERVER_ID     = os.environ.get("SERVER_ID") or ""       # 可选：指定服务器ID（URL中的数字），留空则自动点击第一个服务器的 See
FORCE_RENEW   = os.environ.get("FORCE_RENEW", "false").lower() == "true"  # 可选：设为 true 则忽略本地天数预判，强制尝试续期

BASE_URL = "https://dashboard.katabump.com"

if not (EMAIL and PASSWORD):
    print("ℹ️ 未配置 EMAIL 和 PASSWORD,脚本终止。")
    sys.exit(1)

# 发送tg通知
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

# 通知格式
def format_notification(status: str, extra: str = "", error: str = "", expiry_date: str = "") -> str:
    local_time = time.gmtime(time.time() + 8 * 3600)
    now = time.strftime("%Y-%m-%d %H:%M:%S", local_time)
    if '@' in EMAIL:
        name, domain = EMAIL.split('@', 1)
        if len(name) > 4:
            masked_email = f"{name[:2]}****{name[-2:]}@{domain}"
        else:
            masked_email = f"{name}@{domain}"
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

# ---------- 基础工具 ----------
def js(sb, script, default=None, errors=None):
    try:
        result = sb.execute_script(script)
        return default if result is None else result
    except Exception as e:
        if errors is not None:
            errors.append(f"execute_script: {type(e).__name__}: {e}")
        try:
            result = sb.cdp.evaluate("(function(){ " + script + " })()")
            return default if result is None else result
        except Exception as e2:
            if errors is not None:
                errors.append(f"cdp.evaluate: {type(e2).__name__}: {e2}")
            return default

def find_visible_selector(sb, selectors, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for sel in selectors:
            try:
                if sb.is_element_visible(sel):
                    return sel
            except Exception:
                pass
        time.sleep(0.5)
    return None

# Turnstile 定位失败时的现场诊断快照
def diag_turnstile_dom(sb, errors=None):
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
            out.push(' - ' + ts[j].tagName + ' class=' + cls + ' w=' + Math.round(rr.width) + ' h=' + Math.round(rr.height));
        }
        out.push('window.turnstile=' + (typeof window.turnstile) + ' readyState=' + document.readyState);
        return out.join('\\n');
    """, "")
    for line in str(snap).splitlines():
        print("   [diag] " + line)
    if errors:
        for err in errors:
            print("   [diag][exec-error] " + str(err)[:200])

# 页面注入脚本 (Turnstile)
TURNSTILE_TOKEN_JS = """
try { if (window.turnstile && window.turnstile.getResponse) {
        var t = window.turnstile.getResponse(); if (t) return t; } } catch (e) {}
var el = document.querySelector('input[name="cf-turnstile-response"]');
return el ? (el.value || '') : '';
"""

TURNSTILE_EXISTS_JS = """
return document.querySelector(
    'input[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"], .cf-turnstile'
) !== null;
"""

TS_COORDS_JS = """
function findWidget(root) {
    // 1. 优先精准匹配实际的 Turnstile iframe
    var iframes = root.querySelectorAll('iframe[src*="challenges.cloudflare.com"]');
    for (var i = 0; i < iframes.length; i++) {
        var r = iframes[i].getBoundingClientRect();
        if (r.width > 50 && r.height > 20) return iframes[i];
    }
    // 2. 递归 Shadow DOM 查找
    var all = root.querySelectorAll('*');
    for (var j = 0; j < all.length; j++) {
        if (all[j].shadowRoot) {
            var f = findWidget(all[j].shadowRoot);
            if (f) return f;
        }
    }
    // 3. 兜底匹配外层容器
    var boxes = root.querySelectorAll('.cf-turnstile, [id*="cf-chl"]');
    for (var k = 0; k < boxes.length; k++) {
        var br = boxes[k].getBoundingClientRect();
        if (br.width > 50 && br.height > 20) return boxes[k];
    }
    return null;
}
function boxFromTokenInput() {
    var el = document.querySelector('input[name="cf-turnstile-response"]');
    var cur = el ? el.parentElement : null;
    for (var k = 0; k < 6 && cur; k++) {
        var r = cur.getBoundingClientRect();
        if (r.width > 100 && r.width < 600 && r.height > 30 && r.height < 140) return cur;
        cur = cur.parentElement;
    }
    return null;
}
var hit = findWidget(document) || boxFromTokenInput();
if (!hit) return null;
hit.scrollIntoView({block: 'center', inline: 'center'});
var hr = hit.getBoundingClientRect();
// 如果容器比 300px 宽（通常是居中排版），按内部 300px 宽度推算左起 +30px
var leftEdge = hr.width > 315 ? (hr.x + (hr.width - 300) / 2) : hr.x;
return {cx: Math.round(leftEdge + 32), cy: Math.round(hr.y + hr.height / 2)};
"""

def wait_turnstile_present(sb, timeout=12):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if js(sb, TURNSTILE_EXISTS_JS, False):
            return True
        time.sleep(1)
    return False

def _activate_window():
    if os.name == "nt":
        return

    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", cls], capture_output=True, text=True, timeout=3)
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(["xdotool", "windowactivate", "--sync", wids[0]], timeout=3, stderr=subprocess.DEVNULL)
                time.sleep(0.2)
                return
        except Exception:
            pass
    try:
        subprocess.run(["xdotool", "getactivewindow", "windowactivate"], timeout=3, stderr=subprocess.DEVNULL)
    except Exception:
        pass

def _windows_mouse_click(x: int, y: int):
    try:
        user32 = ctypes.windll.user32
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.08)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.03)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    except Exception:
        pass

def _xdotool_click(x: int, y: int):
    if os.name == "nt":
        _windows_mouse_click(x, y)
        return

    _activate_window()
    try:
        subprocess.run(["xdotool", "mousemove", "--sync", str(x), str(y)], timeout=3, stderr=subprocess.DEVNULL)
        time.sleep(0.15)
        subprocess.run(["xdotool", "click", "1"], timeout=2, stderr=subprocess.DEVNULL)
    except Exception:
        os.system(f"xdotool mousemove {x} {y} click 1 2>/dev/null")

def turnstile_token(sb) -> str:
    token = js(sb, TURNSTILE_TOKEN_JS, "")
    return token if isinstance(token, str) else ""

def _click_turnstile(sb, locate_timeout=10) -> bool:
    coords = None
    errors = []
    deadline = time.time() + locate_timeout
    while time.time() < deadline:
        coords = js(sb, TS_COORDS_JS, None, errors)
        if coords:
            break
        time.sleep(1)
    if not coords:
        print("⚠️ 无法定位 Turnstile 坐标, 打印现场诊断:")
        diag_turnstile_dom(sb, errors)
        return False

    try:
        wi = js(sb, "return '' + (window.screenX || 0) + '|' + (window.screenY || 0) + '|' +"
                    " window.outerHeight + '|' + window.innerHeight;", "")
        parts = str(wi).split("|")
        sx, sy = int(parts[0] or 0), int(parts[1] or 0)
        bar = int(parts[2] or 800) - int(parts[3] or 768)
        ax = int(coords["cx"]) + sx
        ay = int(coords["cy"]) + sy + bar
        print(f"🖱️ 底层点击 Turnstile ({ax}, {ay})")
        _xdotool_click(ax, ay)
        time.sleep(3)
        return True
    except Exception as e:
        print(f"⚠️ 底层点击失败: {e}")
        return False

def click_turnstile(sb) -> bool:
    if _click_turnstile(sb):
        return True
    coords = js(sb, TS_COORDS_JS)
    if coords:
        try:
            if hasattr(sb, "cdp") and hasattr(sb.cdp, "gui_click_x_y"):
                print(f"🖱️ 坐标点击 Turnstile ({coords['cx']},{coords['cy']})")
                sb.cdp.gui_click_x_y(int(coords["cx"]), int(coords["cy"]))
                return True
        except Exception as e:
            print(f"⚠️ 坐标点击失败: {e}")
    try:
        if hasattr(sb, "cdp") and hasattr(sb.cdp, "click_captcha"):
            print("🖱️ 兜底调用cdp点击 ...")
            sb.cdp.click_captcha()
            return True
        print("⚠️ 当前 SeleniumBase 版本无 sb.cdp.click_captcha")
    except Exception as e:
        print(f"⚠️ click_captcha 出错: {e}")
    return False

def solve_turnstile(sb, timeout=90, tag="Turnstile", first_wait=8) -> bool:
    if turnstile_token(sb):
        return True

    deadline = time.time() + timeout
    next_click = time.time() + first_wait
    clicks = 0
    while time.time() < deadline:
        if turnstile_token(sb):
            print(f"✅ {tag}已通过(已获取 token)")
            return True
        if time.time() >= next_click:
            clicks += 1
            print(f"🖱️ 第 {clicks} 次点击 Turnstile 验证框...")
            click_turnstile(sb)
            next_click = time.time() + 10 + random.uniform(0, 3)
        time.sleep(2)
    ok = bool(turnstile_token(sb))
    print(f"{'✅' if ok else '❌'} {tag}{'已通过' if ok else '未通过'}")
    return ok

def handle_turnstile(sb) -> bool:
    print("🛡️ 处理 Turnstile 验证...")
    return solve_turnstile(sb, timeout=90, tag="Turnstile", first_wait=8)

# ---------- ALTCHA 处理（KataBump 续期弹窗专用） ----------
def _altcha_verified(sb) -> bool:
    js_check = """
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
    """
    return bool(js(sb, js_check, False))

def handle_altcha(sb, timeout=25) -> bool:
    print("🛡️ 检测并处理 ALTCHA 验证...")
    # 先判断弹窗内是否存在 ALTCHA
    has_altcha = js(sb, """
        var modal = document.querySelector('#renew-modal') || document;
        return modal.querySelector('.altcha, altcha-widget, input[name="altcha"]') !== null;
    """, False)
    if not has_altcha:
        print("ℹ️ 未检测到 ALTCHA 组件")
        return True

    if _altcha_verified(sb):
        print("✅ ALTCHA 已处于通过状态")
        return True

    # 1. 尝试常规点击复选框
    clicked = False
    checkbox_selectors = [
        '//div[@id="renew-modal"]//div[contains(@class, "altcha")]//input[@type="checkbox"]',
        '#renew-modal .altcha input[type="checkbox"]',
        '//div[contains(@class, "altcha")]//input[@type="checkbox"]',
    ]
    for sel in checkbox_selectors:
        try:
            if sb.is_element_present(sel):
                sb.click(sel)
                clicked = True
                print("🖱️ 已点击 ALTCHA 复选框")
                break
        except Exception:
            pass

    # 2. 若常规点击未成功（例如 Shadow DOM 或元素被 label 遮挡），尝试 JS 点击
    if not clicked:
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
        if clicked:
            print("🖱️ 已通过 JS 点击 ALTCHA 复选框")

    if not clicked:
        print("❌ 未能找到或点击 ALTCHA 复选框")
        return False

    # 3. 轮询等待浏览器完成 PoW 工作量证明计算
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _altcha_verified(sb):
            print("✅ ALTCHA 验证已通过 (已生成 token)")
            return True
        time.sleep(1)

    print("⚠️ 等待 ALTCHA token 超时，将尝试继续提交")
    return True

# 获取当前出口ip
def get_current_ip(proxy_server: str = "") -> str:
    proxies = None
    if proxy_server:
        proxies = {"http": proxy_server, "https": proxy_server}
    response = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=15)
    response.raise_for_status()
    return response.text.strip()

# ---------- KataBump 日期解析 ----------
def get_katabump_expiry(sb) -> str:
    xpaths = [
        '//div[contains(text(), "Expiry")]/following-sibling::div',
        '//div[contains(normalize-space(), "Expiry")]/following-sibling::div[1]',
    ]
    for xp in xpaths:
        try:
            if sb.is_element_present(xp):
                text = sb.get_text(xp).strip()
                if text:
                    return text
        except Exception:
            pass
    return ""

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

# 主流程
def main():
    print("#" * 25)
    print("   KataBump 自动续期")
    print("#" * 25)

    IS_PROXY = os.environ.get("IS_PROXY", "false").lower() == "true"
    PROXY_SERVER = os.environ.get("PROXY_SERVER", "").strip() or "http://127.0.0.1:1080"
    HEADLESS = os.environ.get("HEADLESS", "false").lower() == "true"

    sb_kwargs = {"uc": True, "headless": HEADLESS, "locale_code": "en-US"}

    if IS_PROXY:
        print(f"🔗 挂载代理: {PROXY_SERVER}")
        sb_kwargs["proxy"] = PROXY_SERVER
    else:
        print("🍭 未使用代理，直连访问")

    with SB(**sb_kwargs) as sb:
        try:
            sb.set_window_size(1280, 720)
        except Exception:
            pass
            ip = get_current_ip(PROXY_SERVER if IS_PROXY else "")
            print(f"📍 当前出口IP: {ip}")
        except Exception as e:
            print(f"⚠️ 获取出口 IP 失败: {e}")

        login_ok = False
        login_err = "账号密码登录失败"

        # 1. 登录 KataBump
        print("🚀 启动浏览器...")
        try:
            print(f"🌐 访问 {BASE_URL}/auth/login")
            sb.uc_open_with_reconnect(f"{BASE_URL}/auth/login", reconnect_time=5)
            sb.wait_for_ready_state_complete()
            sb.sleep(4)

            email_sel = find_visible_selector(sb, ['input#email', 'input[name="email"]', 'input[type="email"]'])
            pwd_sel = find_visible_selector(sb, ['input#password', 'input[name="password"]', 'input[type="password"]'])
            if not (email_sel and pwd_sel):
                raise RuntimeError("未找到邮箱或密码输入框")

            print("📧 填写邮箱...")
            sb.input(email_sel, EMAIL)
            sb.sleep(1)
            print("🔑 填写密码...")
            sb.input(pwd_sel, PASSWORD)
            sb.sleep(2)

            if wait_turnstile_present(sb, timeout=10):
                if not handle_turnstile(sb):
                    print("❌ 坐标点击 Turnstile 未通过，打印页面组件诊断并使用 UC 官方方法兜底...")
                    diag_turnstile_dom(sb)
                    try:
                        sb.uc_gui_click_captcha()
                        sb.sleep(5)
                        print(f"🔎 兜底点击后 token 状态: {'已获取' if turnstile_token(sb) else '仍为空'}")
                    except Exception as e:
                        print(f"⚠️ uc_gui_click_captcha 失败: {e}")
            else:
                print("ℹ️ 未检测到 Turnstile")

            sb.sleep(1)
            submit_sel = find_visible_selector(sb, ['button#submit', 'button[type="submit"]'])
            if not submit_sel:
                raise RuntimeError("未找到登录提交按钮")
            sb.click(submit_sel)
            print("🖱️ 提交登录按钮")
            sb.sleep(6)
            sb.wait_for_ready_state_complete()

            current_url = sb.get_current_url()
            current_title = sb.get_title()
            print(f"📝 当前URL: {current_url}, Title: {current_title}")

            if "/dashboard" in current_url and "/auth/login" not in current_url:
                login_ok = True
                print("✅ 登录成功，已进入 Dashboard")
            else:
                if sb.is_element_visible('.alert-danger'):
                    login_err = sb.get_text('.alert-danger').strip().replace('×', '').strip()
                print(f"❌ 登录后未进入 Dashboard，当前URL: {current_url}, 错误: {login_err}")
        except Exception as e:
            login_err = f"{type(e).__name__}: {str(e)[:150]}"
            print(f"❌ 登录过程异常: {login_err}")

        if not login_ok:
            send_telegram_message(format_notification("❌ 登录失败", error=login_err))
            return

        # 2. 进入服务器详情页
        try:
            sb.sleep(2)
            if SERVER_ID:
                target_sel = f'//a[contains(@href, "{SERVER_ID}")]'
                if sb.is_element_present(target_sel):
                    print(f"🔍 进入指定服务器 (ID: {SERVER_ID})...")
                    sb.click(target_sel)
                else:
                    print(f"🔍 直接访问服务器详情页 (ID: {SERVER_ID})...")
                    sb.open(f"{BASE_URL}/servers/edit?id={SERVER_ID}")
            else:
                see_xpath = '//a[contains(normalize-space(), "See")]'
                sb.wait_for_element_present(see_xpath, timeout=15)
                print("🔍 点击第一个服务器的 See 按钮...")
                sb.click(see_xpath)

            sb.wait_for_ready_state_complete()
            sb.sleep(3)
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

        # KataBump 免费服务器周期为 4 天，若剩余 >= 3 天说明刚续过期不久，可直接跳过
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

        # 4. 点击外部 Renew 按钮打开验证弹窗
        outer_renew_xpath = '//button[contains(normalize-space(), "Renew") and not(ancestor::div[@id="renew-modal"])]'
        if not sb.is_element_visible(outer_renew_xpath):
            print("ℹ️ 未找到可用的 Renew 按钮")
            send_telegram_message(
                format_notification(
                    "ℹ️ 未找到续期按钮",
                    extra="请手动登录面板检查服务器状态",
                    expiry_date=current_expiry or "（未获取到）"
                )
            )
            return

        print("🔄 点击 Renew 按钮，等待验证弹窗...")
        try:
            sb.click(outer_renew_xpath)
            sb.wait_for_element_visible('#renew-modal', timeout=15)
            sb.sleep(2)
        except Exception as e:
            print(f"❌ 打开续期弹窗失败: {e}")
            send_telegram_message(
                format_notification("❌ 续期失败", error="点击 Renew 或加载弹窗出错", expiry_date=current_expiry or "（未获取到）")
            )
            return

        # 5. 处理弹窗中的 ALTCHA 验证
        if not handle_altcha(sb, timeout=25):
            send_telegram_message(
                format_notification("❌ 续期失败", error="ALTCHA 验证未通过", expiry_date=current_expiry or "（未获取到）")
            )
            return

        # 6. 点击弹窗内的最终确认 Renew 按钮
        print("🖱️ 点击弹窗内确认续期按钮...")
        confirm_xpath = '//div[@id="renew-modal"]//button[@type="submit" and contains(normalize-space(), "Renew")]'
        try:
            sb.wait_for_element_clickable(confirm_xpath, timeout=10)
            sb.click(confirm_xpath)
        except Exception:
            # 兜底点击弹窗内 submit 按钮
            sb.click('#renew-modal button[type="submit"]')

        sb.sleep(5)
        sb.wait_for_ready_state_complete()

        # 7. 检查结果（错误提示 / 成功提示 / 到期日期变化）
        alert_danger = ""
        if sb.is_element_visible('.alert-danger'):
            alert_danger = sb.get_text('.alert-danger').strip().replace('×', '').strip()

        if alert_danger:
            lower_msg = alert_danger.lower()
            # 如果是还未到可续期时间的提示，归类为“未到续期时间”而非报错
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

        alert_success = ""
        if sb.is_element_visible('.alert-success'):
            alert_success = sb.get_text('.alert-success').strip().replace('×', '').strip()

        sb.refresh()
        sb.wait_for_ready_state_complete()
        sb.sleep(3)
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

if __name__ == "__main__":
    main()
