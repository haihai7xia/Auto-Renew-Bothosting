#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, re, sys, time, requests
from datetime import datetime, timezone
from seleniumbase import SB

# 环境变量配置
EMAIL         = os.environ.get("EMAIL") or ""
PASSWORD      = os.environ.get("PASSWORD") or ""
TG_CHAT_ID    = os.environ.get("TG_CHAT_ID") or ""
TG_BOT_TOKEN  = os.environ.get("TG_BOT_TOKEN") or ""
SERVER_ID     = os.environ.get("SERVER_ID") or ""
FORCE_RENEW   = os.environ.get("FORCE_RENEW", "false").lower() == "true"

BASE_URL = "https://dashboard.katabump.com"

if not (EMAIL and PASSWORD):
    print("ℹ️ 未配置 EMAIL 和 PASSWORD,脚本终止。")
    sys.exit(1)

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

def get_current_ip(proxy_server: str = "") -> str:
    proxies = {"http": proxy_server, "https": proxy_server} if proxy_server else None
    response = requests.get("https://api.ip.sb/ip", proxies=proxies, timeout=15)
    response.raise_for_status()
    return response.text.strip()

def has_turnstile_token(sb) -> bool:
    try:
        val = sb.execute_script("""
            var el = document.querySelector('input[name="cf-turnstile-response"]');
            return el ? (el.value || '') : '';
        """)
        return bool(val and len(str(val)) > 10)
    except Exception:
        return False

def solve_turnstile_uc(sb, max_tries=3) -> bool:
    print("🛡️ 使用 UC 原生方法处理 Turnstile...")
    for i in range(1, max_tries + 1):
        if has_turnstile_token(sb):
            print("✅ Turnstile 已通过")
            return True
        print(f"🖱️ 第 {i} 次调用 uc_gui_click_captcha()...")
        try:
            sb.uc_gui_click_captcha()
        except Exception as e:
            print(f"⚠️ uc_gui_click_captcha 异常: {e}")
        sb.sleep(5)
        if has_turnstile_token(sb):
            print("✅ Turnstile 已通过")
            return True
    print("❌ Turnstile 验证未通过")
    return False

def handle_altcha(sb, timeout=25) -> bool:
    print("🛡️ 处理 ALTCHA 验证...")
    try:
        cb_sel = '#renew-modal .altcha input[type="checkbox"]'
        if sb.is_element_present(cb_sel):
            sb.click(cb_sel)
            print("🖱️ 已点击 ALTCHA 复选框，等待计算...")
        else:
            sb.execute_script("""
                var m = document.querySelector('#renew-modal') || document;
                var cb = m.querySelector('.altcha input[type="checkbox"], input[type="checkbox"]');
                if (cb) cb.click();
            """)
        deadline = time.time() + timeout
        while time.time() < deadline:
            ok = sb.execute_script("""
                var m = document.querySelector('#renew-modal') || document;
                var inp = m.querySelector('input[name="altcha"]');
                if (inp && inp.value && inp.value.length > 10) return true;
                return m.querySelector('.altcha[data-state="verified"], altcha-widget[data-state="verified"]') !== null;
            """)
            if ok:
                print("✅ ALTCHA 验证已通过")
                return True
            sb.sleep(1)
    except Exception as e:
        print(f"⚠️ ALTCHA 处理异常: {e}")
    return True

def get_katabump_expiry(sb) -> str:
    try:
        xp = '//div[contains(normalize-space(), "Expiry")]/following-sibling::div[1]'
        if sb.is_element_present(xp):
            return sb.get_text(xp).strip()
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
            return (dt - datetime.now(timezone.utc).date()).days
        except ValueError:
            continue
    return None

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

    try:
        ip = get_current_ip(PROXY_SERVER if IS_PROXY else "")
        print(f"📍 当前出口IP: {ip}")
    except Exception as e:
        print(f"⚠️ 获取出口 IP 失败: {e}")

    with SB(**sb_kwargs) as sb:
        try:
            sb.set_window_size(1280, 860)
        except Exception:
            pass

        login_ok = False
        login_err = "账号密码登录失败"

        try:
            login_url = f"{BASE_URL}/auth/login"
            print(f"🌐 访问 {login_url}")
            sb.uc_open_with_reconnect(login_url, 5)
            sb.wait_for_ready_state_complete()
            sb.sleep(2)

            print("📧 填写邮箱...")
            sb.type('input[name="email"], input#email, input[type="email"]', EMAIL)
            sb.sleep(0.8)
            print("🔑 填写密码...")
            sb.type('input[name="password"], input#password, input[type="password"]', PASSWORD)
            sb.sleep(1.5)

            if sb.is_element_present('.cf-turnstile, input[name="cf-turnstile-response"]'):
                solve_turnstile_uc(sb, max_tries=3)
            else:
                print("ℹ️ 未检测到 Turnstile")

            # 在提交前截一张图（保留 Turnstile 真实状态）
            try:
                sb.save_screenshot("debug_before_submit.png")
            except Exception:
                pass

            print("🖱️ 提交登录按钮")
            sb.click('button[type="submit"]')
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
                elif "error=captcha" in current_url:
                    login_err = "Turnstile 验证码未通过 (error=captcha)"
                print(f"❌ 登录失败: {login_err}")
        except Exception as e:
            login_err = f"{type(e).__name__}: {str(e)[:150]}"
            print(f"❌ 登录过程异常: {login_err}")
            try:
                sb.save_screenshot("debug_before_submit.png")
            except Exception:
                pass

        if not login_ok:
            send_telegram_message(format_notification("❌ 登录失败", error=login_err))
            send_telegram_photo("debug_before_submit.png", caption="KataBump 提交登录前页面截图")
            return

        # 2. 进入服务器详情页
        try:
            sb.sleep(2)
            if SERVER_ID:
                target = f'a[href*="{SERVER_ID}"]'
                if sb.is_element_present(target):
                    sb.click(target)
                else:
                    sb.open(f"{BASE_URL}/servers/edit?id={SERVER_ID}")
            else:
                sb.click('//a[contains(normalize-space(), "See")]')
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

        if not FORCE_RENEW and days_left is not None and days_left >= 3:
            print(f"⏳ 距离到期还有约 {days_left} 天，暂不需要续期")
            send_telegram_message(
                format_notification(
                    "⏳ 未到续期时间",
                    extra=f"📆 距离到期约 {days_left} 天，跳过本次操作",
                    expiry_date=current_expiry
                )
            )
            return

        # 4. 点击 Renew 按钮打开弹窗
        outer_renew = '//button[contains(normalize-space(), "Renew") and not(ancestor::div[@id="renew-modal"])]'
        if not sb.is_element_visible(outer_renew):
            send_telegram_message(
                format_notification("ℹ️ 未找到续期按钮", extra="请手动检查面板", expiry_date=current_expiry or "（未获取到）")
            )
            return

        sb.click(outer_renew)
        sb.wait_for_element_visible('#renew-modal', timeout=15)
        sb.sleep(2)

        # 5. 处理弹窗验证码
        if sb.is_element_present('#renew-modal .cf-turnstile, #renew-modal input[name="cf-turnstile-response"]'):
            if not solve_turnstile_uc(sb, max_tries=3):
                send_telegram_message(
                    format_notification("❌ 续期失败", error="弹窗 Turnstile 未通过", expiry_date=current_expiry or "（未获取到）")
                )
                return
        elif sb.is_element_present('#renew-modal .altcha, #renew-modal altcha-widget, #renew-modal input[name="altcha"]'):
            handle_altcha(sb, timeout=25)

        # 6. 点击确认续期
        sb.click('#renew-modal button[type="submit"]')
        sb.sleep(5)
        sb.wait_for_ready_state_complete()

        # 7. 判断结果
        if sb.is_element_visible('.alert-danger'):
            alert_danger = sb.get_text('.alert-danger').strip().replace('×', '').strip()
            lower_msg = alert_danger.lower()
            if any(k in lower_msg for k in ["can't renew", "cannot renew", "yet", "before", "cooldown", "already"]):
                send_telegram_message(
                    format_notification("⏳ 未到续期时间", extra=f"💬 面板提示: {alert_danger}", expiry_date=current_expiry or "（未获取到）")
                )
            else:
                send_telegram_message(
                    format_notification("❌ 续期失败", error=alert_danger, expiry_date=current_expiry or "（未获取到）")
                )
            return

        alert_success = sb.get_text('.alert-success').strip().replace('×', '').strip() if sb.is_element_visible('.alert-success') else ""
        sb.refresh()
        sb.wait_for_ready_state_complete()
        sb.sleep(3)
        new_expiry = get_katabump_expiry(sb)

        if alert_success or (new_expiry and new_expiry != current_expiry):
            send_telegram_message(
                format_notification(
                    "✅ 续期成功",
                    extra=f"💬 面板提示: {alert_success}" if alert_success else "到期时间已顺延",
                    expiry_date=new_expiry or current_expiry or "（未获取到）"
                )
            )
        else:
            send_telegram_message(
                format_notification("⚠️ 续期结果未知", extra="到期日期未检测到变化，请登录面板确认", expiry_date=new_expiry or current_expiry or "（未获取到）")
            )

if __name__ == "__main__":
    main()
