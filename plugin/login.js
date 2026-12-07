// SPDX-License-Identifier: GPL-3.0-or-later

function forumWatchesLoginState() {
    if (document.documentElement.dataset.loggedIn === 'true'
        || document.querySelector('.p-navgroup-link--user')) return 'authenticated';
    if (/\/login\/two-step\/?/.test(location.pathname)
        || document.querySelector('input[name="code"], input[name="totp"]')) return 'verification';
    if (document.querySelector('#challenge-form, .cf-turnstile, [name="cf-turnstile-response"], .h-captcha, .g-recaptcha')
        || /^Just a moment/i.test(document.title)) return 'challenge';
    return 'guest';
}

async function forumWatchesLogin(host, username, password) {
    const origin = 'https://' + host;
    if (location.origin !== origin || !/^\/login\/?$/.test(location.pathname)) return 'wrong_page';
    const state = forumWatchesLoginState();
    if (state !== 'guest') return state;
    const input = document.querySelector('form input[name="password"][type="password"]');
    const form = input?.form;
    if (!form || !form.querySelector('input[name="login"]')) return 'no_form';
    const action = new URL(form.getAttribute('action'), location.href);
    if (action.origin !== origin || !/^\/login\/login\/?$/.test(action.pathname)
        || form.method.toLowerCase() !== 'post') return 'no_form';
    const token = form.querySelector('input[name="_xfToken"]')?.value;
    if (!token) return 'no_form';
    const fields = new URLSearchParams({
        login: username, password, remember: '1', _xfToken: token,
        _xfRedirect: origin + '/watched/threads?unread=0'
    });
    const response = await fetch(action.href, {
        method: 'POST', body: fields, credentials: 'same-origin',
        redirect: 'manual', signal: AbortSignal.timeout(18000)
    });
    if (response.type === 'opaqueredirect') return 'sent';
    if ([429, 503].includes(response.status)) {
        return {status: response.status, retryAt: forumWatchesRetryAt(response.headers.get('Retry-After'))};
    }
    if (response.headers.get('cf-mitigated') === 'challenge') return 'challenge';
    if (!response.ok) return 'rejected';
    const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
    if (doc.querySelector('input[name="code"], input[name="totp"], form[action*="two-step"]')) return 'verification';
    if (doc.querySelector('.cf-turnstile, .h-captcha, .g-recaptcha')) return 'challenge';
    return 'sent';
}
