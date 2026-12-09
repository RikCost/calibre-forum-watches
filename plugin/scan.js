// SPDX-License-Identifier: GPL-3.0-or-later

function forumWatchesRetryAt(value, now = Date.now()) {
    const header = (value || '').trim();
    const deadline = /^\d+$/.test(header) ? now + Number(header) * 1000 : Date.parse(header);
    return Number.isFinite(deadline) ? Math.max(now + 1000, Math.min(253402300799000, deadline)) : now + 15 * 60 * 1000;
}

function forumWatchesScan(host, checkpoint = {}, language = 'ru', linksOnly = false) {
    const say = (russian, english) => language === 'ru' ? russian : english;
    const state = {
        message: say('Читаю Watches…', 'Reading Watches…'), account: '', rows: [], failures: [],
        events: [], done: false
    };
    window.forumWatchesStatus = state;
    window.forumWatchesDrain = () => {
        const payload = {
            ...state, rows: state.rows.splice(0), failures: state.failures.splice(0),
            events: state.events.splice(0)
        };
        delete state.resumedIds;
        return JSON.stringify(payload);
    };
    const origin = 'https://' + host;
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    const checkedUrl = (value, base) => {
        const url = new URL(value, base);
        if (url.origin !== origin) throw new Error(say('Переход за пределы форума', 'The link leads outside the forum'));
        url.hash = '';
        return url;
    };
    const template = doc => doc.documentElement.dataset.template || '';
    const loggedIn = doc => doc.documentElement.dataset.loggedIn === 'true'
        || !!doc.querySelector('.p-navgroup-link--user');
    let lastRequest = 0;
    async function get(url) {
        await sleep(Math.max(0, 2000 - (Date.now() - lastRequest)));
        lastRequest = Date.now();
        const response = await fetch(url.href, {
            credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(18000)
        });
        if ([429, 503].includes(response.status) || response.headers.get('cf-mitigated') === 'challenge') {
            const error = new Error(say(
                `Форум остановил запросы (HTTP ${response.status}).`,
                `Forum stopped requests (HTTP ${response.status}).`
            ));
            error.stop = true;
            if ([429, 503].includes(response.status)) {
                state.retryAt = forumWatchesRetryAt(response.headers.get('Retry-After'));
            }
            throw error;
        }
        if (!response.ok) throw new Error(say(`Форум вернул HTTP ${response.status}`, `Forum returned HTTP ${response.status}`));
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        return [doc, checkedUrl(response.url, url)];
    }

    function getWatchRows(doc, base) {
        const rows = new Map();
        for (const row of doc.querySelectorAll('.structItem--thread, .js-threadListItem')) {
            for (const anchor of row.querySelectorAll('.structItem-title a[href]')) {
                const url = new URL(anchor.getAttribute('href'), base);
                const id = url.pathname.match(/^\/threads\/(?:[^/]*\.)?(\d+)(?:\/|$)/)?.[1];
                if (url.origin !== origin || !id) continue;
                const title = anchor.textContent.trim();
                if (!title) continue;
                rows.set(id, {id, title, url: origin + '/threads/' + id + '/'});
                break;
            }
        }
        return rows;
    }

    async function watched() {
        const all = new Map();
        const seen = new Set();
        let url = checkedUrl(location.href, origin);
        let doc = document;
        while (url) {
            if (seen.has(url.href)) throw new Error(say('Зациклилась пагинация Watches', 'The Watches page links form a loop'));
            seen.add(url.href);
            if (!loggedIn(doc)) throw new Error(say(
                'Войдите в аккаунт через кнопку форума.', 'Sign in using the forum button on the Forum sign-in tab.'
            ));
            state.account = doc.querySelector('.p-navgroup-link--user .p-navgroup-linkText')?.textContent.trim()
                || doc.querySelector('.p-navgroup-link--user')?.getAttribute('data-user-id')
                || 'account';
            const rows = getWatchRows(doc, url);
            if (!url.pathname.match(/^\/watched\/threads\/?$/)
                || (!rows.size && !/^watched_threads(?:_|$)/.test(template(doc)))) {
                throw new Error(say('Не удалось распознать страницу Watched threads.', 'Could not recognize the Watched threads page.'));
            }
            for (const [id, row] of rows) all.set(id, row);
            if (linksOnly) state.rows.push(...rows.values());
            state.message = say(
                `Читаю Watches · страниц: ${seen.size}, тем: ${all.size}`,
                `Reading Watches · pages: ${seen.size}, threads: ${all.size}`
            );
            state.events.push(state.message);
            const next = doc.querySelector('.pageNav-jump--next[href], .pageNavSimple-el--next[href], link[rel="next"][href]');
            if (!next) break;
            const nextUrl = checkedUrl(next.getAttribute('href'), url);
            nextUrl.searchParams.set('unread', '0');
            [doc, url] = await get(nextUrl);
        }
        return all;
    }

    function postId(href, base) {
        const url = new URL(href, base);
        if (url.origin !== origin) return null;
        const path = url.pathname.replace(/\/{2,}/g, '/');
        const numeric = value => /^\d+$/.test(value || '') ? value : null;
        return path.match(/^\/posts\/(\d+)(?:\/|$)/)?.[1]
            || url.hash.match(/^#post-(\d+)$/)?.[1]
            || path.match(/^\/threads\/.+\/post-(\d+)\/?$/)?.[1]
            || (path.startsWith('/threads/') && numeric(url.searchParams.get('post')))
            || (path === '/goto/post' && numeric(url.searchParams.get('id')))
            || (path.endsWith('/reply') && numeric(url.searchParams.get('quote')));
    }

    async function marks(row) {
        const [doc, threadUrl] = await get(checkedUrl(row.url, origin));
        if (!/^thread_view(?:_|$)/.test(template(doc))) {
            throw new Error(say('Не удалось распознать страницу темы.', 'Could not recognize the thread page.'));
        }
        const pending = new Map();
        const seen = new Set();
        const ids = new Set();
        const enqueue = (value, base, range = false) => {
            const url = checkedUrl(value, base);
            if (!range) url.searchParams.set('per_page', '200');
            if (!seen.has(url.href)) pending.set(url.href, {url, range});
        };
        for (const link of doc.querySelectorAll('.block-outer-recent-threadmarks a.menuTrigger[href]')) {
            const url = checkedUrl(link.getAttribute('href'), threadUrl);
            if (/\/threadmarks\/?$/.test(url.pathname)) enqueue(url.href, threadUrl);
        }
        if (!pending.size && doc.querySelector('.block-outer-recent-threadmarks')) {
            throw new Error(say('Найдены метки, но не распознан их список.', 'Could not read the threadmark list.'));
        }
        while (pending.size) {
            const [key, {url, range}] = pending.entries().next().value;
            pending.delete(key);
            seen.add(key);
            const [index, resolved] = await get(url);
            const items = index.querySelectorAll('.structItem--threadmark');
            if (!items.length) throw new Error(say('Не удалось распознать список меток глав.', 'Could not recognize the threadmark list.'));
            for (const item of items) {
                const link = item.querySelector('a[data-tp-primary="on"][href]');
                const fetcher = item.querySelector('[data-xf-click="threadmark-fetcher"][data-fetchurl]');
                if (link) {
                    const id = postId(link.getAttribute('href'), resolved)
                        || Array.from(item.querySelectorAll('a[href]'), anchor =>
                            postId(anchor.getAttribute('href'), resolved)).find(Boolean);
                    if (!id) {
                        const path = new URL(link.getAttribute('href'), resolved).pathname.slice(0, 150);
                        throw new Error(say(`Не удалось прочитать ссылку на главу (${path}).`, `Could not read the chapter link (${path}).`));
                    }
                    ids.add(id);
                } else if (fetcher) {
                    enqueue(fetcher.getAttribute('data-fetchurl'), resolved, true);
                } else {
                    throw new Error(say('Не удалось распознать строку метки главы.', 'Could not recognize a threadmark entry.'));
                }
            }
            if (!range) {
                const next = index.querySelector('.pageNav-jump--next[href], .pageNavSimple-el--next[href]');
                if (next) enqueue(next.getAttribute('href'), resolved);
            }
        }
        return [...ids].sort();
    }

    async function run() {
        const rows = await watched();
        if (linksOnly) {
            state.complete = true;
            return;
        }
        const checked = new Set(checkpoint.account === state.account ? checkpoint.checked || [] : []);
        state.resumedIds = Array.from(rows.keys()).filter(id => checked.has(id));
        let index = state.resumedIds.length;
        if (index) {
            state.events.push(say(
                `Продолжаю проверку · уже готово ${index} / ${rows.size}.`,
                `Resuming check · already checked ${index} / ${rows.size}.`
            ));
        }
        for (const row of rows.values()) {
            if (checked.has(row.id)) continue;
            index++;
            state.message = say('Проверяю метки глав ', 'Checking threadmarks ') + `${index} / ${rows.size} · ${row.title}`;
            state.events.push(state.message);
            try {
                const chapters = await marks(row);
                state.rows.push({...row, marks: chapters});
                state.events.push(row.title + say(' — меток глав: ', ' — threadmarks: ') + chapters.length + '.');
            } catch (error) {
                if (error.stop) throw error;
                state.failures.push({...row, error: error.message});
                state.events.push(row.title + ' — ' + error.message);
            }
        }
        state.complete = true;
    }
    run().catch(error => { state.error = error.message; }).finally(() => { state.done = true; });
}
