"""浏览器账号安全设置子模块：设置页 DOM 交互、密码设置与邮箱 OTP 密码重置。"""
from __future__ import annotations

from ._common import *
from .infra import (
    ABOUT_YOU_SUBMIT_LOCKS,
    ABOUT_YOU_SUBMIT_LOCKS_GUARD,
    AUTH_CDN_CACHE_EXTS,
    AUTH_CDN_CACHE_HOST,
    AUTH_CDN_CACHE_MAX_FILE_BYTES,
    AUTH_CDN_CACHE_MAX_MEM_ENTRIES,
    AUTH_CDN_CACHE_TTL_SECONDS,
    AUTH_CDN_STATIC_CACHE,
    AccountFatalError,
    BANDWIDTH_BLOCKED_HOSTS,
    CHATGPT_FRONTEND_BLOCK_HOSTS,
    LOGIN_VERIFICATION_MAX_ATTEMPTS,
    LOGIN_VERIFICATION_RESPONSE_TIMEOUT,
    NeedsLogin,
    NeedsUIFallback,
    PageChannelProbe,
    REGISTRATION_ACCOUNT_PROBE_PATHS,
    REGISTRATION_CAPTURE_CHATGPT_PATHS,
    REGISTRATION_PAGE_ALLOWED_API_PATHS,
    RegistrationReadinessError,
    TurnstileGateError,
    _AuthCdnStaticCache,
    _AuthEndpointObserver,
    _is_cacheable_auth_cdn_asset,
    _redact_auth_diagnostic_text,
    ignore_best_effort_error,
    safe_call,
)


class SecurityBrowserAccountMixin:
    """ChatGPT 设置页导航与账号密码管理辅助方法。"""

    def _settings_surface_text(self, page):
        """Return text from a visible settings surface, never from the normal chat body."""
        js = """() => {
                    const visible = (el) => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const selectors = [
                        '[role="dialog"]',
                        '[data-testid*="settings" i]',
                        '[data-settings-modal]',
                        '[class*="settings-modal" i]',
                        '[class*="settings-dialog" i]'
                    ];
                    const candidates = Array.from(document.querySelectorAll(selectors.join(',')))
                        .filter(visible)
                        .filter(el => String(el.innerText || el.textContent || '').trim().length >= 40)
                        .filter(el => el.querySelectorAll('button, a, [role="button"], [role="tab"], [role="switch"], input').length >= 2)
                        .map(el => String(el.innerText || el.textContent || '').trim())
                        .filter(Boolean)
                        .sort((a, b) => a.length - b.length);
                    return candidates[0] || '';
                }"""
        try:
            return str(page.evaluate(js) or "")
        except Exception:
            return ""

    def _settings_controls_summary(self, page):
        js = """() => {
                    const visible = (el) => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const roots = Array.from(document.querySelectorAll(
                        '[role="dialog"], [data-testid*="settings" i], [data-settings-modal], [class*="settings-modal" i], [class*="settings-dialog" i]'
                    )).filter(visible)
                        .filter(el => String(el.innerText || el.textContent || '').trim().length >= 40)
                        .filter(el => el.querySelectorAll('button, a, [role="button"], [role="tab"], [role="switch"], input').length >= 2);
                    const root = roots.sort((a, b) => String(a.innerText || '').length - String(b.innerText || '').length)[0];
                    if (!root) return [];
                    return Array.from(root.querySelectorAll(
                        'button, a, [role="button"], [role="tab"], [role="switch"], input[type="checkbox"]'
                    )).filter(visible).map(el => {
                        const text = String(el.textContent || el.getAttribute('aria-label') || el.getAttribute('name') || '').trim();
                        const state = el.getAttribute('aria-checked');
                        return state === null ? text : `${text || 'switch'}=${state}`;
                    }).filter(Boolean).slice(0, 30);
                }"""
        try:
            items = page.evaluate(js)
        except Exception:
            return ""
        if not isinstance(items, list):
            return ""
        email = str(getattr(self.account, "email", "") or "").lower()
        redacted = [str(t).replace(email, "<账号>") if email else str(t) for t in items]
        return " | ".join(redacted)[:600]

    def _page_controls_summary(self, page):
        """Small redacted diagnostic used only when the account/settings launcher is missing."""
        js = r"""() => {
                    const visible = (el) => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const nodes = Array.from(document.querySelectorAll(
                        'button, a, [role="button"], [role="menuitem"], [aria-haspopup="menu"], [tabindex="0"], [data-testid]'
                    )).filter(visible);
                    const values = [];
                    for (const el of nodes) {
                        const text = String(
                            el.textContent || el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('data-testid') || ''
                        ).trim().replace(/\s+/g, ' ');
                        if (text && !values.includes(text)) values.push(text.slice(0, 100));
                        if (values.length >= 35) break;
                    }
                    return values;
                }"""
        try:
            items = page.evaluate(js)
        except Exception:
            return ""
        if not isinstance(items, list):
            return ""
        email = str(getattr(self.account, "email", "") or "").lower()
        redacted = [str(t).replace(email, "<账号>") if email else str(t) for t in items]
        return " | ".join(redacted)[:900]

    def _click_settings_entry(self, page):
        selectors = (
            '[data-testid="settings-menu-item"]',
            '[data-testid*="settings" i][role="menuitem"]',
            '[data-testid*="settings" i]',
            'a[href*="settings" i]',
        )
        for sel in selectors:
            try:
                loc = page.locator(sel)
                cnt = min(loc.count(), 8)
                for i in range(cnt):
                    try:
                        item = loc.nth(i)
                        if not item.is_visible(timeout=700):
                            continue
                        item.click(timeout=4000)
                        safe_call(self.log, "已点击 ChatGPT 设置入口", context="click_settings_entry.self.log")
                        return True
                    except Exception:
                        continue
            except Exception:
                continue
        texts = ('Settings', 'Settings & Beta', '设置', '設定', 'Configuración')
        return bool(self._click_visible_text_any(page, texts))

    def _open_sidebar_if_collapsed(self, page):
        selectors = (
            'button[data-testid="open-sidebar-button"]',
            'button[aria-label*="open sidebar" i]',
            'button[aria-label*="sidebar" i]',
            'button[aria-label*="サイドバー" i]',
            'button[aria-label*="侧边栏" i]',
        )
        for sel in selectors:
            try:
                btn = page.locator(sel).first
                if btn.is_visible(timeout=500):
                    btn.click(timeout=3000)
                    time.sleep(0.5)
                    return True
            except Exception:
                continue
        return False

    def _click_profile_menu_launcher(self, page):
        """Locate the account menu using the active Session identity plus UI semantics."""
        js = """async () => {
                    const visible = (el) => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    let user = {};
                    try {
                        const response = await fetch('/api/auth/session', {credentials: 'include'});
                        const session = response.ok ? await response.json() : {};
                        user = session.user || {};
                    } catch (_) {}
                    const identities = [user.email, user.name]
                        .map(value => String(value || '').trim().toLocaleLowerCase())
                        .filter(Boolean);
                    const image = String(user.image || '').trim();
                    const controls = Array.from(document.querySelectorAll(
                        'button, [role="button"], [aria-haspopup="menu"], [tabindex="0"]'
                    )).filter(visible);
                    const excluded = ['attach', 'upload', 'voice', 'dictation', 'send message', 'new chat', 'model selector'];
                    let best = null;
                    let bestScore = -999;
                    for (const el of controls) {
                        const text = String(el.textContent || '').trim().toLocaleLowerCase();
                        const aria = String(el.getAttribute('aria-label') || '').trim().toLocaleLowerCase();
                        const testid = String(el.getAttribute('data-testid') || '').trim().toLocaleLowerCase();
                        const rect = el.getBoundingClientRect();
                        let score = 0;
                        if (identities.some(value => text.includes(value) || aria.includes(value))) score += 160;
                        if (testid.includes('profile') || testid.includes('account')) score += 120;
                        if (aria.includes('profile') || aria.includes('account') || aria.includes('avatar')) score += 90;
                        if (el.getAttribute('aria-haspopup') === 'menu') score += 35;
                        if (el.querySelector('img, [data-testid*="avatar" i], [class*="avatar" i]')) score += 35;
                        if (image && Array.from(el.querySelectorAll('img')).some(img => String(img.src || '').includes(image))) score += 160;
                        if (rect.bottom > innerHeight * 0.68) score += 20;
                        if (rect.left < 360 || rect.right > innerWidth - 260) score += 10;
                        if (excluded.some(value => text.includes(value) || aria.includes(value) || testid.includes(value))) score -= 200;
                        if (score > bestScore) { best = el; bestScore = score; }
                    }
                    if (!best || bestScore < 45) return false;
                    best.scrollIntoView({block: 'center', inline: 'center'});
                    best.click();
                    return true;
                }"""
        try:
            if page.evaluate(js):
                safe_call(self.log, "已通过当前 Session 身份定位并点击账号菜单", context="click_profile_menu_launcher.self.log")
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "click_profile_menu_launcher.page.evaluate", getattr(self, "log", None))
        return False

    def _click_profile_menu_button(self, page, force=False):
        selectors = (
            'button[aria-label*="プロファイルメニュー" i]',
            '[aria-label*="プロファイルメニュー" i]',
            'button[aria-label*="プロフィール" i]',
            'button[data-testid="profile-button"]',
            '[data-testid="accounts-profile-button"]',
        )
        for sel in selectors:
            try:
                loc = page.locator(sel)
                cnt = min(loc.count(), 6)
                for i in range(cnt):
                    try:
                        item = loc.nth(i)
                        if not item.is_visible(timeout=500):
                            continue
                        expanded = item.get_attribute("aria-expanded")
                        if expanded == "true":
                            return True
                        if force:
                            item.click(timeout=4000, force=True)
                        else:
                            item.click(timeout=4000)
                        safe_call(self.log, "已点击 ChatGPT 个人资料菜单按钮", context="click_profile_menu_button.self.log")
                        return True
                    except Exception:
                        continue
            except Exception:
                continue
        js_list = r"""() => Array.from(document.querySelectorAll(
                        'button, [role="button"], [aria-haspopup="menu"]'
                    )).filter(el => {
                        const r = el.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    }).slice(0, 40).map(el => ({
                        t: (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 30),
                        aria: (el.getAttribute('aria-label') || '').slice(0, 40),
                        tid: (el.getAttribute('data-testid') || '').slice(0, 40),
                    })).filter(el => el.t || el.aria || el.tid)
                """
        try:
            items = page.evaluate(js_list)
            if items:
                summary = json.dumps(items, ensure_ascii=False)[:600]
                safe_call(self.log, f"个人菜单按钮未命中，当前可点按钮: {summary}", context="click_profile_menu_button.self.log")
        except Exception as exc:
            ignore_best_effort_error(exc, "click_profile_menu_button.page.evaluate", getattr(self, "log", None))
        return False

    def _security_section_visible(self, page, section="security"):
        section = str(section or "security")
        text = self._settings_surface_text(page)
        if not text:
            return False
        text_lower = text.lower()
        if section == "security":
            hints = (
                'multi-factor authentication', 'multifactor authentication', 'two-factor authentication',
                'log out all devices', '多重身份验证', '多因素认证', '双重验证', '多要素認証',
                '二要素認証', 'すべてのデバイスからログアウト', 'authenticator app',
            )
        else:
            hints = (
                'add password', 'update password', 'change password', 'email address',
                'delete account', '添加密码', '更新密码', '更改密码', '删除账户',
                'パスワード', 'メールアドレス', 'アカウントを削除',
                'contraseña', 'correo electrónico',
            )
        return any(h.lower() in text_lower for h in hints)

    def _settings_section_selected(self, page, section):
        section = str(section or "security").lower()
        if section == "security":
            labels = ('security', 'security & login', 'security and login', '安全', '安全与登录', 'セキュリティ', 'セキュリティとログイン', 'seguridad')
        else:
            labels = ('account', '账户', '账号', 'アカウント', 'cuenta')
        js = """({labels}) => {
                    const wanted = labels.map(value => String(value).trim().toLocaleLowerCase());
                    const visible = el => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                    };
                    const roots = Array.from(document.querySelectorAll(
                        '[role="dialog"], [data-testid*="settings" i], [data-settings-modal], [class*="settings-modal" i], [class*="settings-dialog" i]'
                    )).filter(visible)
                        .filter(el => String(el.innerText || el.textContent || '').trim().length >= 40)
                        .sort((a, b) => String(a.innerText || '').length - String(b.innerText || '').length);
                    const root = roots[0];
                    if (!root) return false;
                    const controls = Array.from(root.querySelectorAll(
                        '[role="tab"], [role="menuitem"], button, a, [role="button"]'
                    )).filter(visible).filter(el => {
                        const text = String(el.textContent || el.getAttribute('aria-label') || '').trim().toLocaleLowerCase();
                        return wanted.some(value => text === value || value.length >= 8 && text.includes(value));
                    });
                    const active = el => {
                        for (const node of [el, el.parentElement].filter(Boolean)) {
                            const ariaSelected = String(node.getAttribute('aria-selected') || '').toLocaleLowerCase();
                            const ariaCurrent = String(node.getAttribute('aria-current') || '').toLocaleLowerCase();
                            const dataState = String(node.getAttribute('data-state') || '').toLocaleLowerCase();
                            const dataActive = String(node.getAttribute('data-active') || '').toLocaleLowerCase();
                            if (ariaSelected === 'true' || ['page', 'true'].includes(ariaCurrent)
                                || ['active', 'selected', 'checked', 'on'].includes(dataState)
                                || dataActive === 'true') return true;
                        }
                        return false;
                    };
                    return controls.some(active);
                }"""
        try:
            return bool(page.evaluate(js, {"labels": list(labels)}))
        except Exception:
            return False

    def _scroll_settings_content(self, page, ratio):
        """Scroll the right-side settings pane so lazily mounted controls become searchable."""
        ratio = max(0.0, min(1.0, float(ratio or 0.0)))
        js_scroll = """({ratio}) => {
                    const visible = el => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                    };
                    const roots = Array.from(document.querySelectorAll(
                        '[role="dialog"], [data-testid*="settings" i], [data-settings-modal], [class*="settings-modal" i], [class*="settings-dialog" i]'
                    )).filter(visible).sort((a, b) => {
                        const ar = a.getBoundingClientRect();
                        const br = b.getBoundingClientRect();
                        return br.width * br.height - ar.width * ar.height;
                    });
                    const root = roots[0] || document.body;
                    const rootRect = root.getBoundingClientRect();
                    const preferred = Array.from(root.querySelectorAll(
                        '[data-radix-scroll-area-viewport], [data-scroll-area-viewport], [data-testid*="scroll" i], [class*="scroll" i]'
                    ));
                    const broad = Array.from(root.querySelectorAll('div, section, main, article, [role="region"]'));
                    const candidates = [root, ...preferred, ...broad]
                        .filter(visible)
                        .map(el => {
                            const r = el.getBoundingClientRect();
                            const s = getComputedStyle(el);
                            const range = Math.max(0, el.scrollHeight - el.clientHeight);
                            const overflow = String(s.overflowY || '').toLocaleLowerCase();
                            const rightPane = r.left >= rootRect.left + rootRect.width * 0.25;
                            const preferredViewport = el.matches(
                                '[data-radix-scroll-area-viewport], [data-scroll-area-viewport], [data-testid*="scroll" i]'
                            );
                            const score = range * Math.max(1, r.width) * (rightPane ? 5 : 1)
                                * (overflow === 'auto' || overflow === 'scroll' ? 4 : 1)
                                * (preferredViewport ? 6 : 1);
                            return {el, r, range, rightPane, score};
                        })
                        .filter(item => item.range > 5 && item.r.width > 180 && item.r.height > 180)
                        .sort((a, b) => b.score - a.score);
                    const target = candidates[0];
                    if (!target) return false;
                    const bounded = Math.max(0, Math.min(1, Number(ratio) || 0));
                    const next = Math.round(target.range * bounded);
                    target.el.scrollTop = next;
                    target.el.dispatchEvent(new Event('scroll', {bubbles: true}));
                    return true;
                }"""
        try:
            ok = bool(page.evaluate(js_scroll, {"ratio": ratio}))
        except Exception:
            ok = False
        if ok:
            return True
        try:
            js_point = """() => {
                    const visible = el => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                    };
                    const dialogs = Array.from(document.querySelectorAll(
                        '[role="dialog"], [data-testid*="settings" i], [data-settings-modal], [class*="settings-modal" i], [class*="settings-dialog" i]'
                    )).filter(visible).sort((a, b) => {
                        const ar = a.getBoundingClientRect();
                        const br = b.getBoundingClientRect();
                        return br.width * br.height - ar.width * ar.height;
                    });
                    const r = (dialogs[0] || document.body).getBoundingClientRect();
                    return {x: r.left + r.width * 0.78, y: r.top + r.height * 0.55};
                }"""
            point = page.evaluate(js_point)
            if isinstance(point, dict):
                x = point.get("x"); y = point.get("y")
                if x is not None and y is not None:
                    page.mouse.move(float(x), float(y))
                    page.mouse.wheel(0, -6000 if ratio >= 1 else (850 if ratio > 0 else -850))
                    return True
        except Exception as exc:
            ignore_best_effort_error(exc, "scroll_settings_content.read_js_point", getattr(self, "log", None))
        return False

    def _click_security_control(self, page, texts):
        js = """({texts}) => {
                    const wanted = texts.map(value => String(value).toLocaleLowerCase());
                    const visible = (el) => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const controls = Array.from(document.querySelectorAll(
                        'button, a, [role="button"], [role="menuitem"], [role="tab"]'
                    )).filter(visible);
                    const textOf = el => String(
                        el.textContent || el.getAttribute('aria-label') || ''
                    ).trim().toLocaleLowerCase();
                    let control = controls.find(el => {
                        const text = textOf(el);
                        return text.length <= 220 && wanted.some(value => text === value);
                    });
                    if (!control) control = controls.find(el => {
                        const text = String(el.textContent || el.getAttribute('aria-label') || '').trim().toLocaleLowerCase();
                        return text.length <= 220 && wanted.some(value =>
                            value.length >= 5 && text.includes(value)
                        );
                    });
                    if (!control) return '';
                    control.scrollIntoView({block: 'center', inline: 'center'});
                    control.click();
                    return String(control.textContent || control.getAttribute('aria-label') || '').trim();
                }"""
        try:
            label = page.evaluate(js, {"texts": list(texts)})
        except Exception:
            return False
        if not label:
            return False
        try:
            self.log(f"账号安全设置页面已点击控件: {str(label)[:48]}")
        except Exception as exc:
            ignore_best_effort_error(exc, "click_security_control.self.log")
        return True

    def _click_settings_row_action(self, page, row_markers, action_markers, allow_control_fallback=False, excluded_control_markers=()):
        js = """({rowMarkers, actionMarkers, allowControlFallback, excludedControlMarkers}) => {
                    const rowsWanted = rowMarkers.map(value => String(value).toLocaleLowerCase());
                    const actionsWanted = actionMarkers.map(value => String(value).toLocaleLowerCase());
                    const excludedWanted = excludedControlMarkers.map(value => String(value).toLocaleLowerCase());
                    const visible = (el) => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const textOf = el => String(el.innerText || el.textContent || el.getAttribute('aria-label') || '')
                        .trim().toLocaleLowerCase();
                    const rows = Array.from(document.querySelectorAll('section, li, tr, div'))
                        .filter(visible)
                        .filter(el => {
                            const value = textOf(el);
                            return value.length < 1600 && rowsWanted.some(marker => value.includes(marker));
                        })
                        .sort((a, b) => textOf(a).length - textOf(b).length);
                    for (const row of rows) {
                        const controls = Array.from(row.querySelectorAll(
                            'button, a, [role="button"], [role="switch"], input[type="checkbox"]'
                        )).filter(visible)
                            .filter(el => !el.disabled && el.getAttribute('aria-disabled') !== 'true')
                            .filter(el => !excludedWanted.some(marker => textOf(el).includes(marker)))
                            .filter(el => {
                                let node = el;
                                for (let depth = 0; node && depth < 6; depth++, node = node.parentElement) {
                                    const value = textOf(node);
                                    if (value.length <= 700 && rowsWanted.some(marker => value.includes(marker))) return true;
                                    if (node === row) break;
                                }
                                return false;
                            });
                        const isCheckedSwitch = el =>
                            el.getAttribute('role') === 'switch' && (
                                el.getAttribute('aria-checked') === 'true'
                                || ['checked', 'on', 'active', 'enabled'].includes(String(el.getAttribute('data-state') || '').toLocaleLowerCase())
                            ) || el.matches('input[type="checkbox"]') && el.checked;
                        const control = controls.find(el => {
                            if (isCheckedSwitch(el)) return false;
                            const value = textOf(el);
                            return actionsWanted.some(marker => value === marker || value.includes(marker));
                        });
                        const uncheckedSwitch = controls.find(el =>
                            (el.getAttribute('role') === 'switch' || el.matches('input[type="checkbox"]')) && !isCheckedSwitch(el)
                        );
                        const fallback = controls.length === 1 && !isCheckedSwitch(controls[0]) ? controls[0] : null;
                        const target = control || (allowControlFallback ? (uncheckedSwitch || fallback) : null);
                        if (!target) continue;
                        target.scrollIntoView({block: 'center', inline: 'center'});
                        target.click();
                        return String(target.textContent || target.getAttribute('aria-label') || target.getAttribute('role') || '').trim();
                    }
                    return '';
                }"""
        try:
            label = page.evaluate(js, {
                "rowMarkers": list(row_markers),
                "actionMarkers": list(action_markers),
                "allowControlFallback": bool(allow_control_fallback),
                "excludedControlMarkers": list(excluded_control_markers),
            })
        except Exception:
            return False
        if not label:
            return False
        try:
            self.log(f"账号安全设置页面已点击操作: {str(label)[:48]}")
        except Exception as exc:
            ignore_best_effort_error(exc, "click_settings_row_action.self.log")
        return True

    def _dismiss_chatgpt_notice_dialogs(self, page):
        """关闭可能挡住个人菜单的公告/条款弹层（続行/继续/Got it 等）。"""
        texts = (
            '続行', '続ける', '同意する', '了解', '閉じる', '继续', '同意', '知道了',
            '我知道了', '关闭', 'Continue', 'Agree', 'Got it', 'Okay', 'OK',
        )
        try:
            if self._click_visible_text_any(page, texts):
                safe_call(self.log, "已关闭 ChatGPT 页面公告/条款弹层", context="dismiss_chatgpt_notice_dialogs.self.log")
                time.sleep(0.8)
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "dismiss_chatgpt_notice_dialogs.self._click_visible_text_any", getattr(self, "log", None))
        return False

    def _open_chatgpt_settings_section(self, page, section):
        section = str(section or "security").lower()
        if section == "security":
            target_hash = "/#settings/Security"
            section_texts = ('Security and login', 'Security & login', 'セキュリティとログイン', '安全与登录', '安全和登录', 'Security', '安全', 'セキュリティ', 'Seguridad')
        else:
            target_hash = "/#settings/Account"
            section_texts = ('Account', '账户', '账号', 'アカウント', 'Cuenta')
        try:
            base = _rw().CHATGPT_BASE_URL.rstrip("/")
            page.goto(f"{base}{target_hash}", wait_until="domcontentloaded", timeout=90000)
        except Exception as exc:
            ignore_best_effort_error(exc, "open_chatgpt_settings_section.rstrip", getattr(self, "log", None))
        # Even when initial visibility looks right (false positive), still try the
        # explicit section navigation to ensure the correct pane lands on top.
        if self._security_section_visible(page, section) and self._settings_section_selected(page, section):
            return True
        if self._click_security_control(page, section_texts):
            time.sleep(0.4)
            if self._security_section_visible(page, section):
                return True
        for attempt in range(1, 6):
            self._dismiss_chatgpt_notice_dialogs(page)
            self._open_sidebar_if_collapsed(page)
            if self._click_profile_menu_launcher(page) or self._click_profile_menu_button(page):
                if self._click_settings_entry(page):
                    time.sleep(0.4)
                    if self._security_section_visible(page, section):
                        return True
                    if self._settings_section_selected(page, section):
                        return True
                    if self._click_security_control(page, section_texts):
                        time.sleep(0.4)
                        if self._security_section_visible(page, section):
                            return True
            try:
                page.keyboard.press("Escape")
            except Exception as exc:
                ignore_best_effort_error(exc, "open_chatgpt_settings_section.press", getattr(self, "log", None))
            time.sleep(0.4)
        summary = self._settings_controls_summary(page)
        try:
            self.log(f"未能打开 ChatGPT {section} 设置页；页面可见操作: {summary[:400]}")
        except Exception as exc:
            ignore_best_effort_error(exc, "open_chatgpt_settings_section.self.log")
        raise RuntimeError(f"未能打开 ChatGPT {section} 设置页；可见操作: {summary[:400]}")

    @staticmethod
    def _password_field_role(locator):
        attrs = ('name', 'autocomplete', 'placeholder', 'aria-label', 'id')
        values = []
        for a in attrs:
            try:
                v = locator.get_attribute(a) or ""
            except Exception:
                v = ""
            values.append(str(v).lower())
        meta = " ".join(values)
        if any(h in meta for h in ('current', 'old password', '现有密码', '当前密码', '旧密码')):
            return "current"
        if any(h in meta for h in ('confirm', 'repeat', '确认密码', '再次输入')):
            return "confirm"
        return "new"

    def _editable_password_inputs(self, page):
        try:
            loc = page.locator('input[type="password"]')
            cnt = min(loc.count(), 12)
            out2 = []
            for i in range(cnt):
                try:
                    item = loc.nth(i)
                    if item.is_visible(timeout=500):
                        out2.append(item)
                except Exception:
                    continue
            return out2
        except Exception:
            return []

    def _fill_password_locator(self, locator, value):
        value = str(value or '')
        try:
            locator.fill(value, timeout=2000)
            return True
        except Exception as exc:
            ignore_best_effort_error(exc, "fill_password_locator.locator.fill", getattr(self, "log", None))
        safe_call(getattr(locator, "click", None), timeout=3000, force=True, context="fill_password_locator.locator.click", log_fn=getattr(self, "log", None))
        safe_call(self.log, "GPT 密码输入框常规填充未生效，改用键盘输入", context="fill_password_locator.self.log")
        safe_call(getattr(locator, "press", None), "Control+A", timeout=3000, context="fill_password_locator.locator.press", log_fn=getattr(self, "log", None))
        try:
            locator.type(value, delay=25, timeout=10000)
            time.sleep(0.3)
            try:
                actual = locator.evaluate("(el) => el.value || ''")
            except Exception:
                actual = ''
            if str(actual or '') == value:
                safe_call(self.log, "GPT 密码输入框已通过键盘输入并确认", context="fill_password_locator.self.log")
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "fill_password_locator.locator.type", getattr(self, "log", None))
        time.sleep(0.2)
        return False

    def _click_account_password_add_fallback(self, page):
        """Click the first settings-page password Add action when label/button are split.

        The Japanese UI renders the static password label separately from generic
        ``追加する`` buttons, so text-in-the-same-row matching can miss it.
        """
        js = r"""() => {
                    const visible = (el) => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const addTexts = ['add', 'add password', 'set password', '追加する', '追加', '設定する', '添加', '设置', 'añadir'];
                    const excluded = [
                        'domain', 'ドメイン', 'builder', 'ビルダー', 'trusted contact', '信頼できる連絡先',
                        'parental', 'ペアレンタル', 'passkey', 'パスキー', 'file', 'upload', 'attachment',
                        'ファイル', 'アップロード', '添付', '文件', '上传'
                    ];
                    const preferred = ['password', 'パスワード', 'login password', 'ログインパスワード', '密码'];
                    const roots = Array.from(document.querySelectorAll(
                        '[role="dialog"], [data-testid*="settings" i], [data-settings-modal], [class*="settings-modal" i], [class*="settings-dialog" i]'
                    )).filter(visible)
                        .filter(el => String(el.innerText || el.textContent || '').trim().length >= 40)
                        .filter(el => el.querySelectorAll('button, a, [role="button"], [role="tab"], [role="switch"], input').length >= 2)
                        .sort((a, b) => String(a.innerText || '').length - String(b.innerText || '').length);
                    const root = roots[0];
                    if (!root) return null;
                    const controls = Array.from(root.querySelectorAll('button, a, [role="button"]'))
                        .filter(visible)
                        .map(el => {
                            const text = String(el.textContent || el.getAttribute('aria-label') || '').trim();
                            const lower = text.toLocaleLowerCase();
                            const rect = el.getBoundingClientRect();
                            let context = '';
                            let node = el;
                            for (let depth = 0; node && depth < 7; depth++, node = node.parentElement) {
                                const value = String(node.innerText || node.textContent || '').trim().replace(/\s+/g, ' ');
                                if (!context && value.length > text.length + 2 && value.length <= 900) context = value;
                            }
                            if (!context) context = text;
                            return {el, text, lower, context, top: rect.top};
                        })
                        .filter(item => addTexts.some(value => item.lower === value || item.lower.includes(value)))
                        .filter(item => !excluded.some(value => item.context.toLocaleLowerCase().includes(value.toLocaleLowerCase())));
                    const passwordControls = controls.filter(item =>
                        preferred.some(value => item.context.toLocaleLowerCase().includes(value.toLocaleLowerCase()))
                    );
                    if (!passwordControls.length) return null;
                    passwordControls.sort((a, b) => a.top - b.top);
                    const target = passwordControls[0];
                    target.el.scrollIntoView({block: 'center', inline: 'center'});
                    target.el.click();
                    return {text: target.text, context: target.context.slice(0, 240), top: target.top};
                }"""
        try:
            result = page.evaluate(js)
        except Exception:
            return False
        if not isinstance(result, dict):
            return False
        try:
            email = str(getattr(self.account, 'email', '') or '').lower()
            ctx = str(result.get('context') or '')
            if email:
                ctx = ctx.replace(email, '<账号>')
            text = str(result.get('text') or 'Add')
            self.log(f"已点击设置页密码添加操作: {text} | {ctx[:180]}")
        except Exception as exc:
            ignore_best_effort_error(exc, "click_account_password_add_fallback.lower", getattr(self, "log", None))
        return True

    def _click_openai_password_action(self, page, action_texts):
        row_markers = ('password', '密码', 'パスワード')
        if not action_texts:
            action_texts = ('add', 'update', 'change', 'set', 'manage', '添加', '更新', '更改', '设置', '管理', '追加', '更新する', '変更', '設定', 'añadir', 'actualizar')
        excluded = ('passkey', 'security key', 'パスキー', 'セキュリティキー', '通行密钥', '安全密钥', '通行金鑰', '安全金鑰', 'clave de acceso', 'llave de seguridad')
        return self._click_settings_row_action(
            page,
            row_markers,
            action_texts,
            False,
            excluded,
        )

    def _open_openai_password_action(self, page, action_texts):
        """Find the password entry across both current ChatGPT settings locations."""
        for section in ('Security', 'Account'):
            safe_call(self.log, f"正在检查 GPT 密码入口: {section} 设置页", context="open_openai_password_action.self.log")
            try:
                self._open_chatgpt_settings_section(page, section)
            except Exception:
                continue
            if self._click_openai_password_action(page, action_texts):
                safe_call(self.log, f"GPT 密码入口已在 {section} 设置页命中", context="open_openai_password_action.self.log")
                return True
            for ratio in (0.0, 0.25, 0.5, 0.75, 1.0):
                self._scroll_settings_content(page, ratio)
                if self._click_openai_password_action(page, action_texts):
                    safe_call(self.log, f"GPT 密码入口已在 {section} 设置页命中", context="open_openai_password_action.self.log")
                    return True
            summary = self._settings_controls_summary(page)
            try:
                self.log(f"{section} 设置页未命中密码入口；可见操作: {summary[:300]}")
            except Exception as exc:
                ignore_best_effort_error(exc, "open_openai_password_action.self.log")
        return False

    def _clear_completed_auth_session(self, page):
        """Drop completed auth-flow state while preserving Cloudflare clearance."""
        try:
            ctx = page.context
            to_clear = []
            for c in ctx.cookies():
                if c.get("name") == "oai-client-auth-session" or "auth.openai.com" in str(c.get("domain") or ""):
                    to_clear.append(c)
            if to_clear:
                safe_call(getattr(ctx, "clear_cookies", None), name="oai-client-auth-session", context="clear_completed_auth_session.ctx.clear_cookies", log_fn=getattr(self, "log", None))
        except Exception as exc:
            ignore_best_effort_error(exc, "clear_completed_auth_session.read_ctx", getattr(self, "log", None))

    def _prepare_password_reset_auth_session(self, page):
        email_addr = str(getattr(self.account, "email", "") or "")
        continue_url = ""
        try:
            cur_url = str(getattr(page, "url", "") or "")
            if "chatgpt.com" in cur_url:
                oauth_url = page.evaluate(
                    """async (email) => {
                        try {
                            const c = await fetch('/api/auth/csrf', {credentials: 'include'});
                            const cj = await c.json();
                            const csrf = (cj && cj.csrfToken) || '';
                            if (!csrf) return '';
                            const qs = new URLSearchParams({
                                prompt: 'login',
                                screen_hint: 'login',
                                login_hint: email || '',
                            });
                            const body = new URLSearchParams({
                                csrfToken: csrf,
                                callbackUrl: 'https://chatgpt.com/',
                                json: 'true',
                            });
                            const r = await fetch('/api/auth/signin/openai?' + qs.toString(), {
                                method: 'POST',
                                credentials: 'include',
                                headers: {'content-type': 'application/x-www-form-urlencoded'},
                                body: body.toString(),
                            });
                            const j = await r.json();
                            return (j && j.url) || '';
                        } catch (e) {
                            return '';
                        }
                    }""",
                    email_addr,
                )
                if isinstance(oauth_url, str) and oauth_url.startswith("http"):
                    continue_url = oauth_url
        except Exception:
            continue_url = ""
        if not continue_url:
            try:
                continue_url = self._authorize_continue_via_api(page)
            except Exception:
                continue_url = ""
        if not continue_url:
            base = AUTH_BASE_URL + "/log-in"
            qs = urlencode({"login_hint": email_addr})
            continue_url = f"{base}?{qs}" if qs else base
        safe_call(getattr(page, "goto", None), continue_url, wait_until="domcontentloaded", timeout=90000, context="prepare_password_reset_auth_session.page.goto", log_fn=getattr(self, "log", None))
        # Wait until auth session cookie appears
        deadline = time.time() + 180
        while time.time() < deadline:
            if self._has_password_reset_auth_session(page):
                return continue_url
            time.sleep(1)
        if "/reset-password" in str(getattr(page, 'url', '') or ''):
            return continue_url
        raise RuntimeError("密码重置认证会话未返回 continue_url")

    def _password_reset_auth_session_value(self, page):
        try:
            cookies = page.context.cookies("https://auth.openai.com")
        except Exception:
            return ""
        for c in cookies:
            if c.get("name") == "oai-client-auth-session":
                return str(c.get("value") or "")
        return ""

    def _has_password_reset_auth_session(self, page):
        return bool(self._password_reset_auth_session_value(page))

    def _password_reset_auth_route_advanced(self, page):
        url = ""
        try:
            url = str(page.url or "")
        except Exception as exc:
            ignore_best_effort_error(exc, "password_reset_auth_route_advanced.str", getattr(self, "log", None))
        if not url or "://" not in url:
            return False
        path = "/" + url.split("://", 1)[1].split("/", 1)[1] if "/" in url.split("://", 1)[1] else ""
        parts = ('email-verification', '/password', '/reset-password', '/mfa', '/consent', '/workspace', '/about-you', '/add-phone', '/phone-verification')
        return any(p in url for p in parts)

    def _wait_for_password_reset_auth_session_ui(self, page, timeout):
        if self.headless:
            if self._has_password_reset_auth_session(page):
                return True
            raise RuntimeError("密码重置触发 Turnstile；当前为无头模式，请关闭无头浏览器后重试")
        safe_call(getattr(page, "goto", None), AUTH_BASE_URL + "/log-in", wait_until="domcontentloaded", timeout=90000, context="wait_for_password_reset_auth_session_ui.page.goto", log_fn=getattr(self, "log", None))
        safe_call(self.log, "密码重置登录触发 Turnstile；已切换到当前浏览器界面，请手动完成人机验证", context="wait_for_password_reset_auth_session_ui.self.log")
        email_submitted = False
        last_log = 0.0
        deadline = time.time() + float(timeout or 60)
        while time.time() < deadline:
            self._ensure_flow_alive(page)
            if self._has_password_reset_auth_session(page):
                safe_call(self.log, "Turnstile 验证已推进，密码重置认证会话已就绪", context="wait_for_password_reset_auth_session_ui.self.log")
                return True
            if not email_submitted:
                try:
                    if self._fill_email_if_visible(page):
                        email_submitted = True
                        safe_call(self.log, "密码重置邮箱已填写并提交，等待当前浏览器完成人机验证", context="wait_for_password_reset_auth_session_ui.self.log")
                except Exception as exc:
                    ignore_best_effort_error(exc, "wait_for_password_reset_auth_session_ui.self._fill_email_if_visible", getattr(self, "log", None))
            remaining = int(deadline - time.time())
            if time.time() - last_log > 15:
                try:
                    url = str(page.url or "")
                    self.log(f"等待 Turnstile 验证完成，剩余约 {remaining}s: {url[:80]}")
                except Exception as exc:
                    ignore_best_effort_error(exc, "wait_for_password_reset_auth_session_ui.str", getattr(self, "log", None))
                last_log = time.time()
            time.sleep(1)
        raise RuntimeError("等待密码重置 Turnstile 验证超时，请在可见浏览器中完成验证后重试")

    def _set_openai_password_via_reset(self, page, new_password):
        """Create a password through the reset OTP protocol when Settings has no row."""
        safe_call(self.log, "Account 设置页没有密码项，改用邮箱 OTP 密码重置流程", context="set_openai_password_via_reset.self.log")
        self._prepare_password_reset_auth_session(page)
        # Send OTP
        resp = self._auth_api(
            page,
            "/api/accounts/password/send-otp",
            method="POST",
            body=None,
            referer=AUTH_BASE_URL + "/reset-password",
            extra_headers={"content-type": "application/json"},
        )
        if not isinstance(resp, dict) or not resp.get("ok"):
            text = str(resp.get("text") if isinstance(resp, dict) else resp)[:800]
            raise RuntimeError(f"密码重置 OTP 发送失败: {text}")
        safe_call(self.log, "密码重置 OTP 已发送，开始读取本次新验证码", context="set_openai_password_via_reset.self.log")
        otp_min_timestamp = time.time()
        reader = self.otp_reader or self._new_otp_reader()
        self.otp_reader = reader
        code = str(reader.wait_for_code(otp_min_timestamp) or "").strip()
        # Navigate to new-password page
        safe_call(getattr(page, "goto", None), AUTH_BASE_URL + "/reset-password/new-password", wait_until="domcontentloaded", timeout=90000, context="set_openai_password_via_reset.page.goto", log_fn=getattr(self, "log", None))
        # Submit reset
        sentinel_token = ""
        try:
            sentinel_token = self._sentinel_req_via_page(page, "password_reset")
        except Exception:
            sentinel_token = ""
        body = {"password": str(new_password)}
        extra_headers = {"content-type": "application/json"}
        if sentinel_token:
            extra_headers["openai-sentinel-token"] = sentinel_token
        resp2 = self._auth_api(
            page,
            "/api/accounts/password/reset",
            method="POST",
            body=body,
            referer=AUTH_BASE_URL + "/reset-password/new-password",
            extra_headers=extra_headers,
        )
        if not isinstance(resp2, dict) or not resp2.get("ok"):
            text = str(resp2.get("text") if isinstance(resp2, dict) else resp2)[:800]
            raise RuntimeError(f"密码重置提交失败: {text}")
        safe_call(self.log, "GPT 密码已通过邮箱 OTP 重置流程更新", context="set_openai_password_via_reset.self.log")
        return "updated"

    def _set_openai_password(self, page, new_password, current_password=None):
        entry_texts = (
            'Add password', 'Update password', 'Change password', 'Set password',
            '添加密码', '更新密码', '更改密码', '设置密码', 'パスワードを追加',
            'パスワードを変更', 'パスワードを追加または更新', 'パスワードを設定',
            'Añadir o actualizar contraseña',
        )
        if not self._open_openai_password_action(page, entry_texts):
            summary = self._settings_controls_summary(page)
            try:
                self.log(f"设置页未显示可操作密码入口；可见操作: {summary[:300]}")
            except Exception as exc:
                ignore_best_effort_error(exc, "set_openai_password.self.log")
            try:
                if getattr(self.account, "openai_password", None) or current_password:
                    self.log("设置页没有密码修改入口，保留账号记录中已保存的 GPT 密码")
                    return "already_configured"
            except Exception as exc:
                ignore_best_effort_error(exc, "set_openai_password.getattr", getattr(self, "log", None))
            return self._set_openai_password_via_reset(page, new_password)
        time.sleep(0.6)
        body_text = ""
        try:
            body_text = (self._security_page_text(page) or "").lower()
        except Exception:
            body_text = ""
        if "email-verification" in body_text or any(h in body_text for h in ('check your email', 'password reset email', '检查你的邮箱', '查看您的邮箱')):
            email_min_timestamp = time.time()
            if not self._handle_security_email_verification_if_visible(page, email_min_timestamp, purpose="GPT 密码设置"):
                raise RuntimeError("email_confirmation_required")
        current_inputs = self._editable_password_inputs(page)
        requires_current = False
        for inp in current_inputs:
            try:
                if self._password_field_role(inp) == "current":
                    requires_current = True
                    break
            except Exception:
                continue
        if requires_current:
            if not current_password:
                return "requires_current_password"
        # Fill new password
        filled_current = False
        filled_new = False
        filled_confirm = False
        new_password_str = str(new_password or '')
        for inp in current_inputs:
            role = "new"
            try:
                role = self._password_field_role(inp)
            except Exception:
                role = "new"
            try:
                if role == "current" and not filled_current:
                    if not self._fill_password_locator(inp, str(current_password or '')):
                        raise RuntimeError("GPT 密码输入框填写失败")
                    filled_current = True
                elif role == "confirm" and not filled_confirm:
                    if not self._fill_password_locator(inp, new_password_str):
                        raise RuntimeError("GPT 密码输入框填写失败")
                    filled_confirm = True
                elif role == "new" and not filled_new:
                    if not self._fill_password_locator(inp, new_password_str):
                        raise RuntimeError("GPT 密码输入框填写失败")
                    filled_new = True
            except RuntimeError:
                raise
            except Exception:
                continue
        if not filled_new:
            raise RuntimeError("GPT 密码输入框填写失败")
        # Submit
        submit_clicked = False
        try:
            form = current_inputs[0].locator("xpath=ancestor::form")
            submit = form.locator('button[type="submit"]').first
            if submit.is_visible(timeout=700):
                submit.click(timeout=5000)
                submit_clicked = True
        except Exception as exc:
            ignore_best_effort_error(exc, "set_openai_password.locator", getattr(self, "log", None))
        if not submit_clicked:
            submit_texts = ('Save password', 'Update password', 'Change password', 'Continue', '保存密码', '更新密码', '更改密码', '继续')
            if not self._click_visible_text_any(page, submit_texts):
                selectors = ('[role="dialog"] button[type="submit"]', 'button[data-testid*="password" i]', 'button[type="submit"]')
                for sel in selectors:
                    try:
                        btn = page.locator(sel).first
                        if btn.is_visible(timeout=1000):
                            btn.click(timeout=5000)
                            submit_clicked = True
                            break
                    except Exception:
                        continue
        if not submit_clicked:
            raise RuntimeError("GPT 密码已填写，但未找到提交按钮")
        time.sleep(2)
        # Detect outcome
        body2 = ""
        try:
            body2 = (self._security_page_text(page) or "").lower()
        except Exception:
            body2 = ""
        success_hints = ('password updated', 'password added', 'password changed', '密码已更新', '密码已添加', '密码修改成功')
        fail_hints = ('incorrect current password', 'password is too short', 'passwords do not match', '当前密码不正确', '密码过短', '密码不匹配')
        if any(h in body2 for h in fail_hints):
            raise RuntimeError("GPT 密码设置被页面校验拒绝")
        if any(h in body2 for h in success_hints):
            return "updated"
        if not any(self._editable_password_inputs(page)):
            return "updated"
        raise RuntimeError("GPT 密码提交后未确认成功，请查看有头浏览器中的页面提示")

