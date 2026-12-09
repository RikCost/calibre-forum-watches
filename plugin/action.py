# SPDX-License-Identifier: GPL-3.0-or-later

from configparser import ConfigParser, Error as ConfigError
from datetime import datetime
from email.utils import parsedate_to_datetime
from functools import partial
import json
from pathlib import Path
from time import monotonic, time
from urllib.parse import urlsplit

from calibre.constants import config_dir
from calibre.gui2 import error_dialog, info_dialog
from calibre.gui2.actions import InterfaceAction
from calibre.utils.config import JSONConfig
from calibre.utils.localization import get_lang
from qt.core import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QHBoxLayout, QLabel, QMenu, QPlainTextEdit, QPushButton, QHeaderView,
    QTabWidget, QTableWidget, QTableWidgetItem, QTimer, QUrl,
    QToolButton, QVBoxLayout, QWidget, Qt,
)
from qt.webengine import QWebEngineLoadingInfo, QWebEnginePage, QWebEngineProfile, QWebEngineView


FORUMS = {
    'forum.questionablequesting.com': 'Questionable Questing',
    'forums.spacebattles.com': 'SpaceBattles',
    'forums.sufficientvelocity.com': 'Sufficient Velocity',
}
PREFS = JSONConfig('plugins/forum_watches')
PREFS.defaults['forums'] = {}
PREFS.defaults['pending'] = {}
PREFS.defaults['links'] = {}
WORLD = 1  # QWebEngineScript.ApplicationWorld


def interface_language():
    locale = get_lang().lower().replace('-', '_')
    return 'ru' if locale.split('_', 1)[0] == 'ru' else 'en'


def tr(russian, english, **values):
    template = russian if interface_language() == 'ru' else english
    return template.format(**values) if values else template


def forum_credentials(personal_ini, host):
    parser = ConfigParser(strict=False, default_section='__forum_watches_defaults__')
    parser.read_string(personal_ini)
    values = {}
    for section in (host, f'{host}:epub'):
        if parser.has_section(section):
            for key in ('username', 'password'):
                if parser.has_option(section, key):
                    values[key] = parser.get(section, key)
    username, password = values.get('username'), values.get('password')
    return (username, password) if username and password else None


def retry_deadline(header, now):
    try:
        deadline = now + int(header) if header.isdecimal() else parsedate_to_datetime(header).timestamp()
        return max(now + 1, min(253402300799, deadline))
    except (ValueError, OverflowError, TypeError):
        return now + 15 * 60


def compare_row(row, previous, account, initial=False):
    same_account = previous.get('account') == account
    old = previous.get('rows', {}).get(row['id']) if same_account else None
    return {
        **row,
        'added': len(set(row['marks']) - set(old['marks'])) if old else 0,
        'new': old is None and same_account and not initial,
    }


def save_run(previous, result):
    """Keep the last successful observation when an individual thread fails."""
    same_account = previous.get('account') == result['account']
    checked = set(result.get('resumed_ids', ())) if same_account else set()
    if not result.get('complete') and not result['rows'] and not checked:
        return previous
    old_rows = previous['rows'] if same_account else {}
    rows = {
        key: row if key in checked else {**row, 'stale': True}
        for key, row in old_rows.items()
        if key in checked or not result.get('complete')
    }
    for row in result['failures']:
        old = old_rows.get(row['id'])
        if old is not None:
            rows[row['id']] = {**old, 'stale': True}
    for row in result['rows']:
        rows[row['id']] = compare_row(row, previous, result['account'], result.get('initial', False))
    return {
        'account': result['account'],
        'time': datetime.now().astimezone().isoformat(),
        'complete': bool(result.get('complete')) and not result['failures'],
        'rows': rows,
    }


def visible_rows(metadata, links):
    saved = metadata.get('rows', {})
    collected = links.get('rows', {})
    links_newer = links.get('time', '') >= metadata.get('time', '')
    if metadata.get('account') != links.get('account') and 'rows' in links:
        return (collected if links_newer else saved).values()
    if not links_newer and metadata.get('complete'):
        return saved.values()
    rows = {} if links_newer and links.get('complete') else dict(saved)
    rows.update({key: {**saved.get(key, {}), **row} for key, row in collected.items()})
    return rows.values()


def download_candidate(row):
    return row.get('marks') is None or bool(row['marks'])


class WatchesAction(InterfaceAction):
    name = 'Forum Watches'
    action_spec = ('Watches', 'view-refresh.png', tr('Проверить подписки на фанфики', 'Check watched fanfiction threads'), None)
    popup_type = QToolButton.ToolButtonPopupMode.MenuButtonPopup

    def genesis(self):
        self.window = None
        self.qaction.triggered.connect(self.open_watches)
        self.menu = QMenu(self.gui)
        self.menu.setToolTipsVisible(True)
        self.qaction.setMenu(self.menu)
        self.check_menu = self.menu.addMenu(tr('Проверить Watches', 'Check Watches'))
        self.links_menu = self.menu.addMenu(tr('Собрать ссылки Watches', 'Collect Watches links'))
        self.check_menu.addAction(tr('Все форумы', 'All forums'), partial(self.check_watches, None))
        self.links_menu.addAction(tr('Все форумы', 'All forums'), partial(self.collect_watches, None))
        for host, label in FORUMS.items():
            self.check_menu.addAction(label, partial(self.check_watches, host))
            self.links_menu.addAction(label, partial(self.collect_watches, host))
        self.resume_action = self.menu.addAction(tr('Продолжить проверку', 'Resume check'), self.resume_watches)
        self.menu.addSeparator()
        self.download_actions = {
            'missing': self.menu.addAction(tr('Скачать отсутствующие', 'Download missing works'), self.download_missing),
            'changed': self.menu.addAction(tr('Скачать новое', 'Download updates'), self.download_changed),
            'library': self.menu.addAction(tr('Обновить книги из библиотеки', 'Update library books'), self.update_library),
        }
        self.menu.addSeparator()
        self.menu.addAction(tr('Вход на форумы', 'Forum sign-in'), self.open_login)
        self.menu.addSeparator()
        self.about_action = self.menu.addAction(tr('Подробнее', 'About Forum Watches'))
        self.about_action.triggered.connect(self.show_about)
        self.menu.aboutToShow.connect(self.update_menu)

    def get_window(self):
        if self.window is None:
            scripts = get_resources(['scan.js', 'login.js'])
            self.window = WatchesWindow(self.gui, *(scripts[name].decode('utf-8') for name in ('scan.js', 'login.js')))
        return self.window

    def open_watches(self):
        window = self.get_window()
        window.show()
        window.raise_()
        window.activateWindow()

    def check_watches(self, host):
        self.run_watches(host, links_only=False)

    def collect_watches(self, host):
        self.run_watches(host, links_only=True)

    def run_watches(self, host, links_only):
        window = self.get_window()
        window.tabs.setCurrentWidget(window.results)
        window.forum_scope.setCurrentIndex(window.forum_scope.findData(host))
        self.open_watches()
        (window.collect if links_only else window.check).click()

    def resume_watches(self):
        window = self.get_window()
        window.tabs.setCurrentWidget(window.results)
        self.open_watches()
        window.resume_button.click()

    def open_login(self):
        window = self.get_window()
        window.tabs.setCurrentWidget(window.login)
        self.open_watches()

    def show_about(self):
        from . import ForumWatches

        version = '.'.join(map(str, ForumWatches.version))
        info_dialog(
            self.gui,
            tr('О плагине Forum Watches', 'About Forum Watches'),
            tr(
                '<p><b>Forum Watches {version}</b> проверяет подписки на Questionable Questing, '
                'SpaceBattles и Sufficient Velocity и передаёт произведения в FanFicFare.</p>'
                '<ul><li><b>Проверить Watches</b> — проверить один форум или все три. '
                'Первая проверка запоминает метки глав, следующие показывают новые.</li>'
                '<li><b>Собрать ссылки</b> — прочитать страницы Watches. Ссылки можно сразу передать в FanFicFare.</li>'
                '<li><b>Продолжить проверку</b> — вернуться к оставшимся темам после остановки или ограничения форума.</li>'
                '<li><b>Скачать новое</b> — передать в FanFicFare произведения с новыми метками и новые подписки.</li>'
                '<li><b>Скачать отсутствующие</b> — скачать произведения с метками, которых ещё нет в библиотеке.</li>'
                '<li><b>Обновить книги из библиотеки</b> — проверить уже скачанные EPUB с трёх форумов, включая книги вне Watches.</li></ul>'
                '<p>Журнал показывает ход проверки. Для входа плагин использует данные из раздела форума в '
                '<code>personal.ini</code> FanFicFare. Войти вручную можно на вкладке «Вход на форумы».</p>'
                '<p><a href="{repository}">Репозиторий на GitHub</a></p>',
                '<p><b>Forum Watches {version}</b> checks watched threads on Questionable Questing, '
                'SpaceBattles and Sufficient Velocity and sends works to FanFicFare.</p>'
                '<ul><li><b>Check Watches</b> checks one forum or all three. '
                'The first check records existing threadmarks. Later checks show new ones.</li>'
                '<li><b>Collect links</b> reads the Watches pages so links can be sent straight to FanFicFare.</li>'
                '<li><b>Resume check</b> picks up the remaining threads after a stop or a forum rate limit.</li>'
                '<li><b>Download updates</b> sends newly watched works and works with new threadmarks to FanFicFare.</li>'
                '<li><b>Download missing works</b> gets watched works with threadmarks that are missing from the library.</li>'
                '<li><b>Update library books</b> checks existing EPUBs from the three forums, including books outside Watches.</li></ul>'
                '<p>The log shows progress as the check runs. For automatic sign-in, the plugin uses credentials from the forum '
                'section of FanFicFare’s <code>personal.ini</code>. Use the Forum sign-in tab to sign in manually.</p>'
                '<p><a href="{repository}">GitHub repository</a></p>',
                version=version,
                repository='https://github.com/RikCost/calibre-forum-watches',
            ),
            show=True,
            show_copy_button=False,
        )

    def update_menu(self):
        window = self.get_window()
        self.check_menu.setEnabled(window.check.isEnabled())
        self.links_menu.setEnabled(window.collect.isEnabled())
        self.resume_action.setEnabled(window.resume_button.isEnabled())
        for name, action in self.download_actions.items():
            action.setEnabled(getattr(window, name).isEnabled())

    def download_missing(self):
        self.get_window().missing.click()

    def download_changed(self):
        self.get_window().changed.click()

    def update_library(self):
        self.get_window().library.click()


class WatchesWindow(QDialog):
    def __init__(self, gui, script, login_script=''):
        super().__init__(gui)
        self.gui = gui
        self.script = script
        self.login_script = login_script
        self.setWindowTitle('Forum Watches')
        self.resize(960, 660)
        self.storage = PREFS['forums']
        self.links = PREFS['links']
        self.links_only = False
        self.pending = PREFS['pending']
        self.queue = []
        self.run_hosts = ()
        self.current = None
        self.phase = ''
        self.messages = {}
        self.updated = set()
        self.partial = None
        self.baseline = {}
        self.checkpoint = {}
        self.last_saved = 0
        self.login_attempted = False

        self.tabs = QTabWidget(self)
        self.results = QWidget()
        result_layout = QVBoxLayout(self.results)
        buttons = QHBoxLayout()
        self.forum_scope = QComboBox()
        self.forum_scope.setAccessibleName(tr('Форумы для проверки', 'Forums to check'))
        self.forum_scope.addItem(tr('Все форумы', 'All forums'), None)
        for host, label in FORUMS.items():
            self.forum_scope.addItem(label, host)
        buttons.addWidget(self.forum_scope)
        self.collect = self.add_button(buttons, tr('Собрать ссылки', 'Collect links'), self.collect_links)
        self.check = self.add_button(buttons, tr('Проверить метки глав', 'Check threadmarks'), self.start)
        self.resume_button = self.add_button(buttons, tr('Продолжить проверку', 'Resume check'), self.resume)
        self.stop_button = self.add_button(buttons, tr('Остановить', 'Stop'), self.stop)
        buttons.addStretch()
        result_layout.addLayout(buttons)
        buttons = QHBoxLayout()
        self.selected = self.add_button(buttons, tr('Скачать выбранные', 'Download selected'), self.download_selected)
        self.changed = self.add_button(buttons, tr('Скачать новое', 'Download updates'), self.download_changed)
        self.missing = self.add_button(buttons, tr('Скачать отсутствующие', 'Download missing works'), self.download_missing)
        self.missing.setToolTip(tr(
            'Передать в FanFicFare отсутствующие в библиотеке ссылки, включая темы с ещё не проверенными метками.',
            'Send missing links to FanFicFare, including threads whose threadmarks have yet to be checked.',
        ))
        self.library = self.add_button(buttons, tr('Обновить книги из библиотеки', 'Update library books'), self.update_library)
        buttons.addStretch()
        result_layout.addLayout(buttons)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        result_layout.addWidget(self.status)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([
            tr('Произведение', 'Work'), tr('Форум', 'Forum'),
            tr('Метки глав', 'Threadmarks'), tr('С последней проверки', 'Since last check'),
        ])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.resizeColumnsToContents()
        self.table.itemSelectionChanged.connect(self.update_buttons)
        result_layout.addWidget(self.table, 1)
        result_layout.addWidget(QLabel(tr('Журнал проверки', 'Activity log')))
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumBlockCount(4000)
        self.details.setFixedHeight(146)
        self.details.setPlaceholderText(tr(
            'Здесь появятся этапы проверки, результаты и ошибки.',
            'Progress, results and errors will appear here.',
        ))
        result_layout.addWidget(self.details)
        self.tabs.addTab(self.results, tr('Результаты', 'Results'))

        self.login = QWidget()
        login_layout = QVBoxLayout(self.login)
        login_text = QLabel(tr(
            'Forum Watches использует username и password из раздела форума в personal.ini FanFicFare. '
            'Здесь можно войти вручную или пройти проверку форума.',
            'Forum Watches uses the username and password from the forum section of FanFicFare’s personal.ini. '
            'Use this tab to sign in manually or complete a forum security check.',
        ))
        login_text.setWordWrap(True)
        login_layout.addWidget(login_text)
        forums = QHBoxLayout()
        self.forum_buttons = [
            self.add_button(forums, label, partial(self.open_manual_login, host))
            for host, label in FORUMS.items()
        ]
        forums.addStretch()
        login_layout.addLayout(forums)
        self.browser = QWebEngineView()
        self.profile = QWebEngineProfile('ForumWatches', self)
        profile_dir = Path(config_dir) / 'plugins' / 'forum_watches_browser'
        self.profile.setPersistentStoragePath(str(profile_dir / 'storage'))
        self.profile.setCachePath(str(profile_dir / 'cache'))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        self.page = QWebEnginePage(self.profile, self.browser)
        self.browser.setPage(self.page)
        self.page.loadingChanged.connect(self.navigation_changed)
        self.browser.loadFinished.connect(self.loaded)
        login_layout.addWidget(self.browser, 1)
        self.tabs.addTab(self.login, tr('Вход на форумы', 'Forum sign-in'))
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        self.timer = QTimer(self)
        self.timer.setInterval(600)
        self.timer.timeout.connect(self.poll)
        self.load_timeout = QTimer(self)
        self.load_timeout.setSingleShot(True)
        self.load_timeout.setInterval(30000)
        self.load_timeout.timeout.connect(self.timeout)
        QApplication.instance().aboutToQuit.connect(self.save_before_exit)
        self.forum_scope.currentIndexChanged.connect(self.update_buttons)
        self.render()

    def add_button(self, layout, title, slot):
        button = QPushButton(title)
        button.clicked.connect(slot)
        layout.addWidget(button)
        return button

    def open_forum(self, host):
        self.browser.load(QUrl(f'https://{host}/watched/threads?unread=0'))

    def open_manual_login(self, host):
        self.browser.load(QUrl(f'https://{host}/login/'))

    def log(self, message):
        prefix = FORUMS.get(self.current)
        self.details.appendPlainText(f'{datetime.now():%H:%M:%S}  ' + (f'{prefix} · ' if prefix else '') + message)
        scrollbar = self.details.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def selected_hosts(self):
        host = self.forum_scope.currentData()
        return (host,) if host in FORUMS else tuple(FORUMS)

    def collect_links(self):
        if not self.current:
            self.start_queue(self.selected_hosts(), continuing=False, links_only=True)

    def start(self):
        if self.current:
            return
        hosts = self.selected_hosts()
        now = time()
        for host in hosts:
            if self.retry_at(host) <= now:
                self.pending[host] = {}
        self.persist()
        self.start_queue(hosts, continuing=False)

    def resume(self):
        hosts = tuple(host for host in self.selected_hosts() if host in self.pending)
        if not self.current and hosts:
            self.start_queue(hosts, continuing=True)

    def start_queue(self, hosts, continuing, links_only=False):
        self.links_only = links_only
        self.messages.clear()
        self.updated.clear()
        if not continuing:
            self.details.clear()
        self.run_hosts = tuple(hosts)
        label = ', '.join(FORUMS[host] for host in self.run_hosts)
        action = tr('Продолжаю проверку', 'Resuming check') if continuing else tr('Начинаю проверку', 'Starting check')
        if links_only:
            action = tr('Собираю ссылки Watches', 'Collecting Watches links')
        self.log(f'{action} · {label}.')
        self.queue = list(self.run_hosts)
        self.next_forum()

    def next_forum(self):
        self.partial = None
        while self.queue:
            self.current = self.queue.pop(0)
            self.checkpoint = self.pending.get(self.current, {})
            retry_at = self.retry_at(self.current)
            if retry_at <= time():
                break
            self.log(tr(
                'До {time} жду окончания ограничения форума.',
                'Waiting until {time} for the forum’s rate limit to expire.',
                time=self.retry_label(retry_at),
            ))
        else:
            self.current = None
        self.update_buttons()
        if not self.current:
            self.render()
            if self.links_only:
                self.log(tr('Сбор ссылок закончен. См. результат по каждому форуму выше.',
                            'Link collection finished. See each forum’s result above.'))
            elif any(host in self.pending for host in self.run_hosts):
                self.log(tr(
                    'Проверка приостановлена. Используйте «Продолжить проверку», когда форумы будут доступны.',
                    'Check paused. Use Resume check when the forums are available.',
                ))
            else:
                self.log(tr('Проверка завершена.', 'Check complete.'))
            return
        self.baseline = self.storage.get(self.current, {})
        self.last_saved = 0
        self.login_attempted = False
        self.phase = 'loading'
        self.status.setText(FORUMS[self.current] + ' · ' + tr('открываю Watches…', 'opening Watches…'))
        self.log(tr('Открываю Watches.', 'Opening Watches.'))
        self.load_timeout.start()
        self.open_forum(self.current)

    def loaded(self, ok):
        if self.phase not in ('loading', 'login_form'):
            return
        url = self.browser.url()
        if url.scheme() != 'https' or url.host() != self.current:
            self.finish_forum(error=tr(
                'Страница Watches недоступна. Проверьте вход на вкладке «Вход на форумы».',
                'Could not open Watches. Check your session on the Forum sign-in tab.',
            ))
            return
        self.page.runJavaScript(
            self.login_script + '\nforumWatchesLoginState();', WORLD,
            partial(self.login_state, self.current, self.phase, ok, url.path()),
        )

    def navigation_changed(self, info):
        if self.phase not in ('loading', 'login_form') or info.url().host() != self.current:
            return
        code = info.errorCode()
        if info.errorDomain() != QWebEngineLoadingInfo.ErrorDomain.HttpStatusCodeDomain or code not in (429, 503):
            return
        try:
            headers = {bytes(key).lower(): bytes(value) for key, value in info.responseHeaders()}
            retry_after = headers.get(b'retry-after', b'').decode('ascii', errors='ignore').strip()
        except (AttributeError, TypeError):
            retry_after = ''
        self.phase = 'rate_limited'
        QTimer.singleShot(0, partial(self.defer_forum, self.current, code, retry_deadline(retry_after, time())))

    def defer_forum(self, host, code, deadline):
        if self.current == host:
            self.finish_forum(
                {'account': '', 'rows': [], 'failures': [], 'retry_at': deadline},
                error=tr('Форум остановил запросы (HTTP {code}).', 'Forum stopped requests (HTTP {code}).', code=code),
            )

    def login_state(self, host, phase, ok, path, state):
        if self.current != host or self.phase != phase:
            return
        if state in ('verification', 'challenge'):
            self.auth_result(host, state)
            return
        if state == 'authenticated':
            if path.rstrip('/') != '/watched/threads':
                if self.phase == 'login_form':
                    self.phase = 'loading'
                    self.load_timeout.start()
                    self.open_forum(host)
                else:
                    self.finish_forum(error=tr(
                        'После входа форум перенаправил со страницы Watches.',
                        'The forum redirected away from Watches after sign-in.',
                    ))
            else:
                self.log(tr('Вход подтверждён. Читаю список подписок.', 'Signed in. Reading watched threads.'))
                self.scan()
            return
        if state != 'guest' or not ok and self.phase == 'login_form':
            self.finish_forum(error=tr(
                'Не удалось открыть страницу форума. Проверьте вкладку «Вход на форумы».',
                'Could not open the forum page. Check the Forum sign-in tab.',
            ))
            return
        if phase == 'login_form':
            self.submit_login(host)
        elif self.login_attempted:
            self.auth_result(host, 'rejected')
        else:
            settings = self.credentials(host)
            if settings:
                self.login_attempted = True
                self.phase = 'login_form'
                self.load_timeout.start()
                self.log(tr(
                    'Сессии нет. Открываю форму входа с настройками personal.ini.',
                    'No active session. Opening the sign-in form using personal.ini settings.',
                ))
                self.browser.load(QUrl(f'https://{host}/login/'))
            else:
                self.finish_forum(error=tr(
                    'В personal.ini нет данных для входа в раздел этого форума. Войдите вручную.',
                    'The forum section of personal.ini has no credentials. Sign in manually.',
                ))

    def credentials(self, host):
        if 'FanFicFare' not in self.gui.iactions:
            return None
        try:
            from calibre_plugins.fanficfare_plugin.fff_util import get_fff_personalini
            return forum_credentials(get_fff_personalini(), host)
        except (ConfigError, ImportError, TypeError):
            self.log(tr(
                'Не удалось прочитать настройки входа из personal.ini.',
                'Could not read sign-in settings from personal.ini.',
            ))
            return None

    def submit_login(self, host):
        settings = self.credentials(host)
        if not settings:
            self.auth_result(host, 'no_form')
            return
        self.phase = 'submitting'
        self.load_timeout.start()
        self.log(tr('Отправляю форму входа форуму.', 'Submitting the sign-in form.'))
        arguments = ','.join(json.dumps(value) for value in (host, *settings))
        self.page.runJavaScript(
            self.script + '\n' + self.login_script + '\nwindow.forumWatchesAuth = null; forumWatchesLogin(' + arguments
            + ').then(value => { window.forumWatchesAuth = value; }, () => { window.forumWatchesAuth = "network"; });',
            WORLD,
        )
        self.timer.start()

    def auth_result(self, host, state):
        if self.current != host or not state:
            return
        self.timer.stop()
        if state in ('sent', 'authenticated'):
            self.phase = 'loading'
            self.load_timeout.start()
            self.open_forum(host)
            return
        errors = {
            'verification': tr(
                'Форум запросил код подтверждения. Завершите вход вручную.',
                'The forum requested a verification code. Finish signing in manually.',
            ),
            'challenge': tr(
                'Форум запросил проверку браузера или CAPTCHA. Завершите вход вручную.',
                'The forum requested a browser or CAPTCHA check. Finish signing in manually.',
            ),
            'rejected': tr(
                'Вход не подтверждён. Проверьте данные в personal.ini или попробуйте войти вручную.',
                'Sign-in failed. Check your personal.ini credentials or sign in manually.',
            ),
            'network': tr(
                'Запрос на вход не завершился. Проверьте, открывается ли форум.',
                'The sign-in request did not complete. Check whether the forum is reachable.',
            ),
        }
        self.finish_forum(error=errors.get(state, tr(
            'Форма входа не распознана. Войдите на форум вручную.',
            'Could not recognize the sign-in form. Sign in manually.',
        )))

    def scan(self):
        self.load_timeout.stop()
        self.phase = 'scanning'
        self.partial = {'account': '', 'rows': [], 'failures': []}
        arguments = ','.join(json.dumps(value) for value in (
            self.current, self.checkpoint, interface_language(), self.links_only,
        ))
        self.page.runJavaScript(self.script + '\nforumWatchesScan(' + arguments + ');', WORLD)
        self.timer.start()

    def poll(self):
        host = self.current
        if self.phase == 'scanning':
            self.page.runJavaScript(
                'window.forumWatchesDrain?.() || null', WORLD,
                partial(self.read_progress, host),
            )
        elif self.phase == 'submitting':
            self.page.runJavaScript('window.forumWatchesAuth || null', WORLD, partial(self.read_auth_result, host))

    def read_auth_result(self, host, state):
        if self.phase == 'submitting':
            if isinstance(state, dict) and state.get('retryAt'):
                self.defer_forum(host, state['status'], state['retryAt'] / 1000)
            else:
                self.auth_result(host, state)

    def read_progress(self, host, value):
        if self.phase != 'scanning' or self.current != host:
            return
        report = json.loads(value) if value else None
        if report is None:
            self.finish_forum(self.partial, error=tr(
                'Страница изменилась во время проверки или скрипт не запустился.',
                'The page changed during the check or the scanner failed to start.',
            ))
            return
        self.partial['account'] = report['account']
        if report['account']:
            self.partial['initial'] = (
                self.checkpoint.get('initial', False)
                if self.checkpoint.get('account') == report['account']
                else self.baseline.get('account') != report['account']
            )
        if 'resumedIds' in report:
            self.partial['resumed_ids'] = report['resumedIds']
        if report.get('retryAt'):
            self.partial['retry_at'] = report['retryAt'] / 1000
        self.partial['rows'].extend(report['rows'])
        self.partial['failures'].extend(report['failures'])
        for event in report['events']:
            self.log(event)
        for row in report['rows']:
            if self.links_only:
                known = self.baseline.get('rows', {}).get(row['id']) if self.baseline.get('account') == report['account'] else None
                self.preview_row(host, {**(known or {}), **row})
            else:
                self.preview_row(host, compare_row(row, self.baseline, report['account'], self.partial.get('initial', False)))
        checked = len(self.partial.get('resumed_ids', ())) + len(self.partial['rows'])
        progress = tr('готово: {checked}, ошибок: {errors}', 'checked: {checked}, errors: {errors}',
                      checked=checked, errors=len(self.partial['failures']))
        self.status.setText(
            f'{FORUMS[host]} · {report["message"]} · {progress}'
        )
        if report['done']:
            self.partial.update(complete=report.get('complete', False), error=report.get('error'))
            self.finish_forum(self.partial)
        elif report['rows'] and monotonic() - self.last_saved >= 15:
            self.store_progress(self.partial)

    def timeout(self):
        if self.phase in ('loading', 'login_form', 'submitting'):
            self.phase = ''
            self.browser.stop()
            self.finish_forum(error=tr('Форум не ответил за 30 секунд.', 'The forum did not respond within 30 seconds.'))

    def stop(self):
        self.timer.stop()
        self.load_timeout.stop()
        self.phase = ''
        self.save_before_exit()
        self.log(tr('Проверка остановлена. Полученные результаты сохранены.', 'Check stopped. Progress saved.'))
        self.current = None
        self.queue.clear()
        self.browser.stop()
        self.browser.setUrl(QUrl('about:blank'))
        self.render()
        self.status.setText(tr(
            'Сбор остановлен. Полученные ссылки сохранены.', 'Link collection stopped. Collected links were saved.',
        ) if self.links_only else tr(
            'Проверка остановлена. Нажмите «Продолжить проверку», чтобы проверить оставшиеся темы.',
            'Check stopped. Use Resume check to process the remaining threads.',
        ))

    @staticmethod
    def retry_label(timestamp):
        return datetime.fromtimestamp(timestamp).strftime('%d.%m %H:%M:%S')

    def retry_at(self, host):
        return max(self.links.get(host, {}).get('retry_at', 0), self.pending.get(host, {}).get('retry_at', 0))

    def persist(self):
        with PREFS:
            PREFS['forums'] = self.storage
            PREFS['pending'] = self.pending
            PREFS['links'] = self.links

    def save_before_exit(self):
        if self.current and self.partial:
            self.store_progress(self.partial)

    def store_progress(self, report):
        host = self.current
        if self.links_only:
            previous = self.links.get(host, {})
            saved = dict(previous)
            if report['rows'] or report.get('complete'):
                rows = previous.get('rows', {}) if previous.get('account') == report['account'] and not report.get('complete') else {}
                saved.update(account=report['account'], time=datetime.now().astimezone().isoformat(),
                             complete=report.get('complete', False),
                             rows={**rows, **{row['id']: row for row in report['rows']}})
            if report.get('retry_at'):
                saved['retry_at'] = report['retry_at']
            self.links[host] = saved
            self.persist()
            self.last_saved = monotonic()
            return
        snapshot = save_run(self.baseline, report)
        if snapshot is not self.baseline:
            self.storage[host] = snapshot
            self.updated.add(host)
        if report.get('complete') and not report['failures']:
            self.pending.pop(host, None)
        else:
            checkpoint = dict(self.checkpoint)
            if 'resumed_ids' in report:
                checkpoint = {
                    'account': report['account'],
                    'initial': report.get('initial', False),
                    'checked': report['resumed_ids'] + [row['id'] for row in report['rows']],
                }
            if report.get('retry_at'):
                checkpoint['retry_at'] = report['retry_at']
            self.pending[host] = checkpoint
        self.persist()
        self.last_saved = monotonic()

    def finish_forum(self, report=None, error=None):
        self.phase = ''
        self.timer.stop()
        self.load_timeout.stop()
        host = self.current
        notes = []
        if report is not None:
            error = error or report.get('error')
            self.store_progress(report)
            notes.extend(f'{row["title"]} — {row["error"]}' for row in report['failures'])
            if self.links_only:
                self.log(tr('Собрано ссылок: {count}.', 'Links collected: {count}.',
                            count=len({row['id'] for row in report['rows']})))
            else:
                self.log(tr(
                    'За этот запуск проверено тем: {checked}, с метками: {marked}, ошибок: {errors}.',
                    'Threads checked this run: {checked}. With threadmarks: {marked}. Errors: {errors}.',
                    checked=len(report['rows']), marked=sum(bool(row['marks']) for row in report['rows']),
                    errors=len(report['failures']),
                ))
        if error:
            notes.insert(0, error)
            self.log(error)
        if report and report.get('retry_at'):
            self.log(tr(
                'Продолжение для этого форума доступно после {time}.',
                'You can resume this forum after {time}.',
                time=self.retry_label(report['retry_at']),
            ))
        if not self.links_only:
            self.messages[host] = notes
        self.next_forum()

    def render(self):
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.rows = []
        self.row_slots = {}
        last_checks = []
        for host, label in FORUMS.items():
            saved = self.storage.get(host, {})
            if saved:
                timestamp = datetime.fromisoformat(saved['time']).astimezone()
                last_checks.append(f'{label} {timestamp:%d.%m %H:%M}')
            for row in visible_rows(saved, self.links.get(host, {})):
                self.rows.append({**row, 'host': host})
        self.rows.sort(key=lambda row: (
            not self.has_change(row),
            not bool(row.get('marks')), row['title'].casefold(),
        ))
        self.table.setRowCount(len(self.rows))
        for index, row in enumerate(self.rows):
            self.row_slots[(row['host'], row['id'])] = index
            self.write_row(index, row)
        self.table.blockSignals(False)
        if self.pending:
            remaining = ', '.join(FORUMS[host] for host in FORUMS if host in self.pending)
            status = tr('Можно продолжить проверку · ', 'Resume available · ') + remaining
        elif self.rows and (self.links_only or not last_checks):
            status = tr('Ссылки готовы к передаче в FanFicFare.', 'Links are ready to send to FanFicFare.')
        elif last_checks:
            status = tr('Последняя проверка · ', 'Last check · ') + ' · '.join(last_checks)
        else:
            status = tr(
                'Первая проверка запоминает текущие метки глав. При необходимости форум запросит вход.',
                'The first check records existing threadmarks. The forum may ask you to sign in.',
            )
        self.status.setText(status)
        self.update_buttons()

    def preview_row(self, host, row):
        row = {**row, 'host': host}
        key = (host, row['id'])
        index = self.row_slots.get(key)
        if index is None:
            index = len(self.rows)
            self.row_slots[key] = index
            self.rows.append(row)
            self.table.insertRow(index)
        else:
            self.rows[index] = row
        self.write_row(index, row)

    def write_row(self, index, row):
        change = ''
        if row.get('stale') or self.messages.get(row['host']) and row['host'] not in self.updated:
            change = tr('Проверка не завершена', 'Check incomplete')
        elif row.get('added'):
            change = f'+{row["added"]}'
        elif row.get('new'):
            change = tr('Новая подписка', 'Newly watched')
        marks = row.get('marks')
        count = tr('Не проверены', 'Unchecked') if marks is None else str(len(marks))
        values = [row['title'], FORUMS[row['host']], count, change]
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setToolTip(row['url'] if column == 0 else value)
            self.table.setItem(index, column, item)

    def selection(self):
        return [self.rows[index.row()] for index in self.table.selectionModel().selectedRows()]

    def has_change(self, row):
        return (
            not row.get('stale')
            and (row['host'] in self.updated or not self.messages.get(row['host']))
            and bool(row.get('added') or (row.get('new') and row.get('marks')))
        )

    def update_buttons(self):
        scanning = self.current is not None
        self.forum_scope.setEnabled(not scanning)
        self.collect.setEnabled(not scanning)
        self.check.setEnabled(not scanning)
        self.resume_button.setEnabled(not scanning and any(host in self.pending for host in self.selected_hosts()))
        self.stop_button.setEnabled(scanning)
        for button in self.forum_buttons:
            button.setEnabled(not scanning)
        self.selected.setEnabled(not scanning and bool(self.selection()))
        self.changed.setEnabled(not scanning and any(map(self.has_change, self.rows)))
        self.missing.setEnabled(not scanning and any(
            row['host'] in self.selected_hosts() and download_candidate(row) for row in self.rows
        ))
        self.library.setEnabled(not scanning)

    def fanficfare(self):
        action = self.gui.iactions.get('FanFicFare')
        if action is None or not hasattr(action, 'add_dialog'):
            error_dialog(self, 'Forum Watches', tr(
                'Установите и включите FanFicFare в Calibre.', 'Install and enable FanFicFare in Calibre.',
            ), show=True)
            return None
        return action

    def send(self, rows, action=None, collision=None):
        if action is None:
            action = self.fanficfare()
        if action is None or not rows:
            return
        dialog = action.add_new_dialog
        if dialog.isVisible():
            info_dialog(self, 'Forum Watches', tr(
                'Завершите открытое скачивание в окне FanFicFare.',
                'Finish the pending download in the FanFicFare window first.',
            ), show=True)
            return
        from calibre_plugins.fanficfare_plugin.prefs import UPDATE
        action.add_dialog(False, '\n'.join(row['url'] for row in rows))
        dialog.fileform.setCurrentText('epub')
        dialog.collision.setCurrentText(collision or UPDATE)
        self.hide()
        dialog.raise_()
        dialog.activateWindow()

    def download_selected(self):
        self.send(self.selection())

    def download_changed(self):
        self.send([row for row in self.rows if self.has_change(row)])

    def download_missing(self):
        action = self.fanficfare()
        if action is None:
            return
        hosts = self.selected_hosts()
        rows = [row for row in self.rows
                if row['host'] in hosts and download_candidate(row) and not action.do_id_search(row['url'])]
        if not rows:
            info_dialog(self, 'Forum Watches', tr(
                'В выбранных форумах нет новых для библиотеки ссылок.',
                'No links are missing from the library for the selected forums.',
            ), show=True)
            return
        from calibre_plugins.fanficfare_plugin.prefs import SKIP
        self.send(rows, action, SKIP)

    def update_library(self):
        action = self.fanficfare()
        if action is None:
            return
        from calibre_plugins.fanficfare_plugin.prefs import UPDATE, prefs
        if prefs['fileform'] != 'epub':
            info_dialog(self, 'Forum Watches', tr(
                'Выберите EPUB в настройках FanFicFare для обновления книг.',
                'Select EPUB in the FanFicFare settings to update library books.',
            ), show=True)
            return
        api = self.gui.current_db.new_api
        identifiers = api.all_field_for('identifiers', api.all_book_ids())
        ids = []
        for book_id, fields in identifiers.items():
            url = fields.get('url') or fields.get('uri') or ''
            try:
                host = urlsplit(url.replace('|', ':')).hostname
            except ValueError:
                continue
            if host in FORUMS:
                ids.append(book_id)
        if not ids:
            info_dialog(self, 'Forum Watches', tr(
                'В библиотеке нет книг со ссылкой на один из трёх форумов в идентификаторах.',
                'No books in this library list one of the three forums in their identifiers.',
            ), show=True)
            return
        self.hide()
        action.update_dialog(False, id_list=sorted(ids), extraoptions={'collision': UPDATE})
