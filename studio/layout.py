from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabWidget,
)

from .document import COLORS, FONTS, MODES
from .media import Monitor
from .theme import STYLE, add, button, combo, icon, label, logo, panel, rule, slider
from .timeline import Timeline


class Workspace:
    def build(self):
        self.setWindowIcon(logo())
        self.resize(1440, 900)
        self.setMinimumSize(980, 635)
        self.setAcceptDrops(True)
        root = panel(True, 0, 4, "root")
        self.setCentralWidget(root)
        self.setStyleSheet(STYLE)
        self.make_menu()
        center = QSplitter(Qt.Horizontal)
        self.vertical = QSplitter(Qt.Vertical)
        for split in (center, self.vertical):
            split.setHandleWidth(4)
            split.setChildrenCollapsible(False)
        center.addWidget(self.left())
        center.addWidget(self.middle())
        center.addWidget(self.right())
        center.setSizes([258, 844, 330])
        center.setStretchFactor(1, 1)
        self.vertical.addWidget(center)
        self.vertical.addWidget(self.bottom())
        self.vertical.setSizes([508, 257])
        self.vertical.setStretchFactor(0, 1)
        self.note = label("拖入影片，或按 Ctrl + O 開啟檔案", "quiet")
        self.note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.save_state = label("", "quiet")
        self.progress = QProgressBar()
        self.progress.setFixedSize(165, 9)
        self.progress.setTextVisible(False)
        self.cancel = button("取消工作", self.jobs.cancel, "link")
        self.cancel.hide()
        self.progress.hide()
        foot = add(
            panel(False, (14, 0, 14, 0), 10, "root"),
            (self.note, 1),
            self.progress,
            self.cancel,
            self.save_state,
        )
        foot.setMinimumHeight(26)
        self.head = self.top()
        add(root, self.head, (self.vertical, 1), foot)

    def make_menu(self):
        self.actions = {}

        def menu(name, items):
            m = self.menuBar().addMenu(name)
            for title, key, fn in items:
                if not title:
                    m.addSeparator()
                    continue
                a = QAction(title, self)
                if key:
                    a.setShortcut(QKeySequence(key))
                a.triggered.connect(lambda checked=False, f=fn: f())
                m.addAction(a)
                self.actions[title] = a
            return m

        m = menu(
            "檔案",
            [
                ("新專案", "Ctrl+N", self.new),
                ("匯入影片", "Ctrl+O", self.open_video),
                ("開啟專案", "Ctrl+Shift+O", self.open_project),
                ("還原上次工作階段", "", self.recover),
                ("儲存專案", "Ctrl+S", self.save),
                ("另存專案", "Ctrl+Shift+S", lambda: self.save(True)),
                ("匯出成品", "Ctrl+E", self.export),
                ("結束", "Alt+F4", self.close),
            ],
        )
        self.recent_menu = m.addMenu("最近專案")
        self.recent_menu.aboutToShow.connect(self.list_recent)
        menu(
            "編輯",
            [
                ("復原", "Ctrl+Z", self.undo),
                ("重做", "Ctrl+Y", self.redo),
                ("尋找字幕", "Ctrl+F", self.find),
                ("移除影片", "", self.remove),
            ],
        )
        menu(
            "字幕",
            [
                ("語音辨識", "Ctrl+R", self.recognize),
                ("匯入原文 SRT", "Ctrl+I", self.open_srt),
                ("匯入譯文 SRT", "", lambda: self.open_srt(True)),
                ("翻譯字幕", "", self.translate),
                ("AI 翻譯工作室", "Ctrl+Shift+T", self.ai_studio),
                ("鎖定或解鎖譯文", "Ctrl+L", self.toggle_lock),
                ("新增字幕", "Ctrl+Return", self.insert),
                ("分割字幕", "Ctrl+B", self.divide),
                ("與下一句合併", "Ctrl+M", self.join),
                ("刪除本句", "Ctrl+Delete", self.erase),
                ("下一個問題", "F8", self.next_problem),
            ],
        )
        menu(
            "AI 音訊",
            [
                ("開啟音訊面板", "Ctrl+Shift+A", self.show_audio),
                ("消除人聲", "", lambda: self.select_sound("mix")),
                ("提取人聲", "", lambda: self.select_sound("voice")),
                ("還原原音", "", lambda: self.select_sound("original")),
                ("匯出音軌 WAV", "", self.save_wave),
                ("一鍵製作卡拉 OK", "", self.karaoke),
            ],
        )
        menu(
            "播放",
            [
                ("播放或暫停", "F5", self.toggle),
                ("重播本句", "F6", self.replay),
                ("上一句", "Alt+Up", lambda: self.step(-1)),
                ("下一句", "Alt+Down", lambda: self.step(1)),
                ("上一格", "Alt+Left", lambda: self.frame_step(-1)),
                ("下一格", "Alt+Right", lambda: self.frame_step(1)),
            ],
        )
        menu(
            "檢視",
            [(n, "Ctrl+" + str(i + 1), lambda j=i: self.set_mode(j)) for i, n in enumerate(MODES)]
            + [("顯示整片", "Ctrl+0", lambda: self.zoom.setValue(0))],
        )
        menu("說明", [("拾幕操作指南", "F1", self.guide), ("關於拾幕", "", self.about)])

    def top(self):
        self.filename = label("拾幕  Studio", "heading")
        self.filename.setMaximumWidth(215)
        self.filename.setMinimumWidth(25)
        self.filename.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.filename.setStyleSheet("background:transparent")
        self.modes = []
        self.undo_btn = icon("e7a7", self.undo, "復原  Ctrl+Z")
        self.redo_btn = icon("e7a6", self.redo, "重做  Ctrl+Y")
        self.export_btn = button("匯出成品", self.export, "primary", "SRT、ASS 或燒錄影片  Ctrl+E")
        self.asr = button("語音辨識", self.recognize, "border", "以 Whisper 產生字幕  Ctrl+R")
        for i, n in enumerate(MODES):
            b = button(n, lambda j=i: self.set_mode(j), tip="Ctrl+" + str(i + 1))
            b.setCheckable(True)
            b.setMinimumWidth(86)
            self.modes.append(b)
        self.modes[0].setChecked(True)
        bar = add(
            panel(False, (10, 7, 16, 7), 6),
            icon("e8e5", self.open_video, "匯入影片  Ctrl+O"),
            icon("e74e", self.save, "儲存專案  Ctrl+S"),
            (self.filename, 1),
            1,
            *self.modes,
            2,
            self.undo_btn,
            self.redo_btn,
            self.asr,
            button("AI 翻譯", self.ai_studio, "border", "語境翻譯與校稿  Ctrl+Shift+T"),
            self.export_btn,
        )
        return bar

    def left(self):
        self.library = QTabWidget()
        self.library.setMinimumWidth(196)
        self.files = QListWidget()
        self.files.setIconSize(QSize(76, 48))
        self.files.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.files.currentRowChanged.connect(self.activate)
        self.files.setWordWrap(False)
        self.tracks = []
        group = panel(True, (12, 9, 12, 12), 9)
        add(group, (self.files, 1), rule(), label("字幕與聲音軌", "heading"))
        for key, title in [("original", "T1    原文"), ("translated", "T2    譯文"), ("muted", "A1    原音")]:
            cb = QCheckBox(title)
            cb.clicked.connect(lambda v, k=key: self.track(k, v))
            cb.setToolTip("勾選的軌道會出現在預覽與匯出成品中")
            self.tracks.append(cb)
            add(group, cb)
        add(
            group,
            rule(),
            button("＋  匯入影片", self.open_video, "border"),
            button("載入 SRT", self.open_srt, "border"),
        )
        self.library.addTab(group, "專案媒體")
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜尋原文或譯文")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_rows)
        self.listing = QListWidget()
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.listing.currentRowChanged.connect(self.pick)
        self.issues = button("檢查字幕  F8", self.next_problem, "border")
        captions = add(panel(True, (9, 10, 9, 10)), self.search, (self.listing, 1), self.issues)
        self.library.addTab(captions, "字幕清單")
        return self.library

    def middle(self):
        self.monitor = Monitor()
        self.monitor.clicked.connect(self.toggle)
        self.monitor.frameReady.connect(self.got_frame)
        self.info = label("", "quiet")
        self.stack = QStackedWidget()
        self.stack.addWidget(self.monitor)
        welcome = panel(True, 8, 12)
        welcome.setObjectName("welcomePanel")
        welcome.setStyleSheet(
            "QWidget#welcomePanel {background:#111118} QWidget#buttons {background:transparent}"
        )
        self.restore_btn = button("接續上次工作", self.recover, "link")
        self.restore_btn.setVisible(self.recovery.exists())
        row = add(
            panel(),
            1,
            button("匯入影片", self.open_video, "primary"),
            button("開啟專案", self.open_project, "border"),
            1,
        )
        row.setObjectName("buttons")
        add(
            welcome,
            1,
            label("\ue714", "icon", Qt.AlignCenter),
            label("將影片拖曳到這裡", "welcome", Qt.AlignCenter),
            label("開啟影片後，可直接辨識語音或載入 SRT", "quiet", Qt.AlignCenter),
            row,
            self.restore_btn,
            1,
        )
        self.stack.addWidget(welcome)
        self.stack.setCurrentIndex(1)
        self.time_label = label("00:00:00.000", "time")
        self.play_btn = button("\ue768", self.toggle, "play", "播放 / 暫停   空白鍵")
        self.play_btn.setFixedSize(34, 34)
        self.speed = combo(["0.5×", "0.75×", "1.0×", "1.25×", "1.5×", "2.0×"])
        self.speed.setCurrentIndex(2)
        self.speed.currentTextChanged.connect(lambda s: self.player.setPlaybackRate(float(s[:-1])))
        self.mute = icon("e767", self.mute_toggle, "A1 聲音開關，會套用到匯出")
        self.safety = QCheckBox("安全框")
        self.safety.setChecked(True)
        self.safety.toggled.connect(self.toggle_guide)
        self.safety.hide()
        self.scrub = slider(0, 1, 0)
        self.scrub.sliderMoved.connect(self.seek)
        self.scrub.sliderReleased.connect(lambda: self.seek(self.scrub.value()))
        self.scrub.setFocusPolicy(Qt.NoFocus)
        ctrls = add(
            panel(False, (12, 3, 12, 6), 4),
            self.time_label,
            1,
            icon("e892", lambda: self.step(-1), "上一句  Alt+↑"),
            self.play_btn,
            icon("e893", lambda: self.step(1), "下一句  Alt+↓"),
            1,
            self.mute,
            self.speed,
        )
        top = add(panel(False, (14, 7, 12, 6)), label("節目監看器", "heading"), 1, self.safety, self.info)
        return add(panel(True, 0, 0), top, rule(), (self.stack, 1), self.scrub, ctrls)

    def right(self):
        self.props = QTabWidget()
        self.props.setMinimumWidth(283)
        self.row_label = label("尚無字幕", "heading")
        self.row_label.setStyleSheet("color:#d3bdff")
        self.row_time = label("", "quiet")
        self.fields = []
        times = panel(False, 0, 10)
        for i, title in enumerate(["開始", "結束"]):
            f = QLineEdit()
            f.setObjectName("clock")
            f.setAlignment(Qt.AlignCenter)
            f.setPlaceholderText("00:00:00.000")
            f.setMaxLength(12)
            f.editingFinished.connect(self.commit_time)
            f.textEdited.connect(lambda _: self.player.pause())
            self.fields.append(f)
            add(times, (add(panel(True, 0, 4), label(title, "quiet"), f), 1))
        self.source = QPlainTextEdit()
        self.translation = QPlainTextEdit()
        for e, s in [(self.source, "新增字幕或開始語音辨識"), (self.translation, "輸入譯文，或使用翻譯功能")]:
            e.setPlaceholderText(s)
            e.setMinimumHeight(58)
            e.setTabChangesFocus(True)
            e.textChanged.connect(self.on_text)
        self.order = combo(["原文在上", "譯文在上"])
        self.order.activated.connect(lambda i: self.change("reverse", bool(i)))
        self.translate_btn = button("翻譯…", self.translate, "link")
        self.lock_btn = button("鎖定", self.toggle_lock, "link", "防止自動翻譯改寫本句  Ctrl+L")
        self.editor = add(
            panel(True, (14, 9, 14, 12), 6),
            add(panel(), self.row_label, 1, self.row_time),
            times,
            add(panel(), label("原文", "quiet"), 1, button("重播本句", self.replay, "link")),
            (self.source, 1),
            add(
                panel(),
                label("譯文", "quiet"),
                1,
                self.lock_btn,
                button("AI 校稿", self.ai_studio, "link"),
                self.translate_btn,
            ),
            (self.translation, 1),
            add(panel(), label("雙語排列", "quiet"), 1, self.order),
        )
        self.props.addTab(self.scroller(self.editor), "字幕屬性")
        style = panel(True, 15, 11)
        self.typeface = combo(list(FONTS))
        self.typeface.activated.connect(lambda i: self.change("font", FONTS[i]))
        self.color = combo(["白色", "暖黃", "紫羅蘭", "薄荷綠", "亮黃"])
        self.color.activated.connect(lambda i: self.change("color", COLORS[i]))
        add(style, label("原文樣式", "heading"), self.typeface, self.color)
        self.sliders = {}
        for key, name, lo, hi in [
            ("size", "字級", 24, 96),
            ("outline", "描邊粗細", 0, 8),
            ("margin", "底部留白 %", 2, 38),
        ]:
            s = slider(lo, hi, lo)
            v = label("", "time")
            self.sliders[key] = (s, v)
            s.valueChanged.connect(lambda n, k=key: self.style_value(k, n))
            add(style, add(panel(), label(name), 1, v), s)
        note = label("樣式套用到整支影片與 ASS 字幕。SRT 僅保留時間與文字。", "quiet")
        note.setWordWrap(True)
        add(style, note, 1)
        self.props.addTab(self.scroller(style), "字體樣式")
        self.effect = combo(["無", "淡入淡出  ·  130 ms", "卡拉 OK · 逐句掃色"])
        self.effect.activated.connect(lambda i: self.change("animation", i))
        self.props.addTab(add(panel(True, 14, 12), label("整句進出效果", "heading"), self.effect, 1), "動畫")
        self.build_audio()
        return self.props

    def scroller(self, child):
        a = QScrollArea()
        a.setWidgetResizable(True)
        a.setWidget(child)
        a.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        return a

    def bottom(self):
        self.timeline = Timeline()
        self.timeline.seek.connect(self.seek)
        self.timeline.selected.connect(self.pick)
        self.timeline.trimmed.connect(self.trim)
        self.zoom = slider(0, 100, 0)
        self.zoom.setMaximumWidth(165)
        self.zoom.valueChanged.connect(self.timeline.set_zoom)
        self.loop = button("循環本句", lambda: None, tip="播放時只重複所選字幕段落")
        self.loop.setCheckable(True)
        self.duration_label = label("00:00:00.000", "time")
        bar = add(
            panel(False, (14, 4, 14, 4), 4, "bar"),
            self.duration_label,
            button("＋ 新增", self.insert, tip="Ctrl+Enter"),
            button("分割", self.divide, tip="Ctrl+B"),
            button("合併", self.join, tip="與下一句合併  Ctrl+M"),
            button("刪除", self.erase, tip="Ctrl+Delete"),
            self.loop,
            button("尋找", self.find, tip="Ctrl+F"),
            1,
            button("整片", lambda: self.zoom.setValue(0)),
            icon("e71f", lambda: self.adjust_zoom(-10), "縮小"),
            self.zoom,
            icon("e8a3", lambda: self.adjust_zoom(10), "放大"),
        )
        return add(panel(True, 0, 0), bar, (self.timeline, 1))
