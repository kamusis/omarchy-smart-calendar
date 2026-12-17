import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model
import "AgendaHelpers.js" as Agenda

// The clock's calendar popup: a month grid with ISO week numbers, built to
// sit beside the weather panel — same hero-over-detail composition, same
// spacing scale, same small-caps labels.
//
// The grid is a read-out rather than a picker: today is the only marked
// day, and the only thing that moves is which month is on screen —
// chevrons, the scroll wheel, and the arrow keys all step it.
//
// BarWidget.qml owns the bar label and hands this panel the button to
// anchor against.
Panel {
  id: root
  moduleName: "io.github.kamusis.smart-calendar"
  ipcTarget: "io.github.kamusis.smart-calendar"
  manageIpc: false

  property var anchorItem: null

  // The bar tracks the widget mounted in its slot — BarWidget.qml — not this
  // nested panel. Everything the bar identifies a panel by has to be that
  // widget: the popout coordinator (and with it the open-panel dot under the
  // pill) compares against `slot.activeItem`, and switchPanelFrom looks the
  // slot up the same way.
  property var hostWidget: null
  readonly property var barIdentity: hostWidget || root

  // ---- Today. The wall clock keeps this honest across midnight so the
  //      highlight rolls over without the panel being reopened.
  property date today: new Date()
  readonly property string todayKey: Model.keyForDate(today)
  property string selectedKey: todayKey

  // ---- Google Calendar (.ics) agenda state.
  // Reads ~/.config/omarchy/calendar.json via fetch_events.py (no secrets on CLI).
  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  readonly property string calendarConfigPath: Quickshell.env("HOME") + "/.config/omarchy/calendar.json"
  readonly property string calendarCachePath: Quickshell.env("HOME") + "/.cache/omarchy/calendar-events.json"
  readonly property string travelCachePath: Quickshell.env("HOME") + "/.cache/omarchy/calendar-travel.json"
  readonly property string fetchScriptPath: Qt.resolvedUrl("fetch_events.py").toString().replace(/^file:\/\//, "")
  readonly property string enrichScriptPath: Qt.resolvedUrl("enrich_travel.py").toString().replace(/^file:\/\//, "")
  readonly property string syncWecomScriptPath: Qt.resolvedUrl("sync_wecom.py").toString().replace(/^file:\/\//, "")

  property var eventsByDate: ({})
  property var calendarsList: []
  property var travelByKey: ({})
  property var travelInProgress: ({})
  property string travelOriginLabel: ""
  property string travelRoutingProvider: ""
  property string travelAiDestination: ""
  property string agendaStatus: "loading"
  property string agendaError: ""
  property int calendarCount: 0
  property int refreshMinutes: 15
  property bool wecomSyncEnabled: false
  property bool skipNextWecomSync: false
  property bool agendaFetching: false
  property double lastSyncMs: 0
  property double nowMs: Date.now()
  property string activeView: "month"

  // UI preferences stored in Omarchy shell.json via persistSettings (never mutates calendar.json).
  readonly property var hiddenCalendars: {
    var v = setting("hiddenCalendars", [])
    return Array.isArray(v) ? v : []
  }
  readonly property bool showBarEventPill: setting("showBarEventPill", true) !== false
  readonly property int barPillLeadMinutes: {
    var raw = setting("barPillLeadMinutes", 60)
    var n = Number(raw)
    return isFinite(n) && n >= 0 ? n : 60
  }
  readonly property bool showRouteMaps: setting("showRouteMaps", true) !== false

  readonly property var selectedEvents: eventsForDate(selectedKey)
  readonly property var todayEvents: eventsForDate(todayKey)
  readonly property string selectedDateLabel: formatSelectedDate(selectedKey)
  readonly property var upcomingGroupsList: Agenda.upcomingGroups(root.eventsByDate, root.todayKey, 14, root.hiddenCalendars)

  // Live top-bar pill summary read by BarWidget.qml.
  readonly property var barPill: root.showBarEventPill
    ? Agenda.computeBarPill(
        root.eventsByDate,
        root.travelByKey,
        root.todayKey,
        root.nowMs,
        root.hiddenCalendars,
        root.barPillLeadMinutes,
        {
          leaveIn: strings.t("bar.leaveIn"),
          leaveNow: strings.t("bar.leaveNow"),
          inMin: strings.t("bar.inMin"),
          inHours: strings.t("bar.inHours"),
          until: strings.t("bar.until")
        }
      )
    : ({ visible: false, text: "", tooltip: "", color: "", urgent: false })
  readonly property string barPillText: root.barPill.visible ? String(root.barPill.text) : ""
  readonly property string barPillTooltip: root.barPill.tooltip ? String(root.barPill.tooltip) : ""
  readonly property string barPillColor: root.barPill.color ? String(root.barPill.color) : ""
  readonly property bool barPillUrgent: Boolean(root.barPill.urgent)

  // The month on screen. Stepping moves this and nothing else: the grid is
  // a read-out, not a picker, so there is no per-day cursor to keep in sync.
  property int viewYear: today.getFullYear()
  property int viewMonth: today.getMonth()
  // A wheel notch steps one month, and a touchpad adds up its smaller deltas
  // until they make a notch's worth.
  property real wheelAccumulator: 0

  // Local noon, so a first of the month with no midnight (Havana, April 2012)
  // still names its own month; UTC would name the previous one west of Greenwich.
  readonly property date viewDate: new Date(viewYear, viewMonth, 1, 12)
  readonly property bool viewingCurrentMonth: viewYear === today.getFullYear() && viewMonth === today.getMonth()

  // Pinned to today, not to the month being browsed — stepping through the
  // calendar does not change how much of the year is gone.
  readonly property real yearDone: Model.yearProgress(today.getFullYear(), today.getMonth(), today.getDate())
  readonly property int yearDonePercent: Model.yearProgressPercent(today.getFullYear(), today.getMonth(), today.getDate())

  // Memento mori, for anyone who goes looking: double-tapping the year bar
  // asks for a birth year and a life expectancy, and a second bar tracks one
  // against the other. A birth year rather than an age, so it keeps counting
  // on its own. Without one the bar stays hidden.
  readonly property int birthYear: Model.parseBirthYear(setting("birthYear", 0), today.getFullYear())
  readonly property int age: Model.ageFromBirthYear(birthYear, today.getFullYear())
  readonly property int lifeExpectancy: Model.parseLifeExpectancy(setting("lifeExpectancy", 0))
  readonly property real lifeDone: Model.lifeProgress(age, lifeExpectancy)
  readonly property int lifeDonePercent: Model.lifeProgressPercent(age, lifeExpectancy)
  property bool editingLife: false

  // Unset falls through to the locale's own first day, so a fresh install
  // starts out matching the rest of the desktop rather than a hardcoded
  // convention. Clicking the grid's "W" heading writes the choice back to
  // shell.json.
  readonly property int weekStart: Model.normalizedWeekStart(setting("weekStartDay", null), labelLocale.firstDayOfWeek)
  // Names and the default week start follow the Omarchy language rather than
  // the system locale, which only catches up at the next login.
  readonly property var labelLocale: Qt.locale(Commons.I18n.formatLocale)
  // Qt's MMMM is the genitive form ("октября"), right beside a day but not
  // in a month heading, so the title takes the standalone name ("октябрь")
  // and lets each language order it against the year.
  readonly property string monthYearLabel: Commons.I18n.t("clock.monthYear")
    .arg(labelLocale.standaloneMonthName(viewMonth, Locale.LongFormat))
    .arg(viewDate.toLocaleDateString(labelLocale, "yyyy"))
  readonly property string nextWeekStartLabel: labelLocale.dayName(Model.toggledWeekStart(weekStart), Locale.LongFormat)
  readonly property var weekdays: Model.weekdayOrder(weekStart)
  readonly property var weeks: Model.monthGrid(viewYear, viewMonth, weekStart, todayKey)


  // Guarded so the widget renders before the bar is injected (the bar-widget
  // contract instantiates it bare).
  readonly property color contentForeground: bar ? bar.foreground : Commons.Color.foreground
  readonly property string contentFontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property int cellWidth: Style.space(52)
  readonly property int cellHeight: Style.space(42)
  readonly property int cellSpacing: Style.space(2)
  readonly property int weekColumnWidth: Style.space(32)
  readonly property int gutterWidth: Style.space(14)

  function open() {
    root.nowMs = Date.now()
    refresh()
    travelCacheFile.reload()
    root.controller.show()
    if (root.agendaStatus === "loading" || (root.calendarCount > 0 && (Date.now() - root.lastSyncMs) > 300000)) {
      root.syncCalendar()
    }
  }

  function close() {
    // Dismissing the panel mid-edit would otherwise leave the inputs up,
    // waiting behind a closed popup for the next time it opens.
    if (root.editingLife) root.cancelEditingLife()
    root.controller.hide()
  }

  function toggle() {
    if (root.opened) root.close()
    else root.open()
  }

  function switchPanel(direction) {
    if (root.bar && typeof root.bar.switchPanelFrom === "function")
      return root.bar.switchPanelFrom(root.barIdentity, direction)
    return false
  }

  function refresh() {
    root.today = new Date()
    root.nowMs = Date.now()
    root.goToToday()
  }

  function tickNow(dateObj) {
    root.nowMs = dateObj ? dateObj.getTime() : Date.now()
  }

  // The same catch-up for the calendar's own clock, which is how today moves
  // after a sleep that crossed midnight. Its onDateChanged keeps a browsed
  // month, where refresh() would send it back to today.
  function resync() {
    root.nowMs = Date.now()
    clock.resync()
  }

  function goToToday() {
    root.viewYear = today.getFullYear()
    root.viewMonth = today.getMonth()
    root.selectedKey = root.todayKey
  }

  function selectDay(dayObj) {
    if (!dayObj || !dayObj.key) return
    root.selectedKey = String(dayObj.key)
    if (!dayObj.inMonth) {
      root.viewYear = dayObj.year
      root.viewMonth = dayObj.month
    }
  }

  function jumpToDateKey(key) {
    var parts = String(key || "").split("-")
    if (parts.length !== 3) return
    root.viewYear = parseInt(parts[0], 10)
    root.viewMonth = parseInt(parts[1], 10) - 1
    root.selectedKey = String(key)
    root.activeView = "month"
  }

  function eventsForDate(key) {
    return Agenda.visibleEventsForDate(root.eventsByDate, key, root.hiddenCalendars)
  }

  function dayChipsForDate(key) {
    return Agenda.dayChips(eventsForDate(key), String(Commons.Color.accent))
  }

  function dayPreviewForDate(key) {
    return Agenda.dayHoverPreview(eventsForDate(key), root.travelByKey, 5)
  }

  function colorForEvent(ev) {
    return Agenda.eventColor(ev, String(Commons.Color.accent))
  }

  function inkForBg(hex) {
    return Agenda.inkOnColor(String(hex || ""))
  }

  function isEventOngoing(ev) {
    return Agenda.isEventNow(ev, root.nowMs)
  }

  function isEventPast(ev) {
    return Agenda.hasEventEnded(ev, root.nowMs)
  }

  function isCalendarHidden(calName) {
    return Agenda.isCalendarHidden(calName, root.hiddenCalendars)
  }

  function toggleCalendarHidden(calName) {
    var target = String(calName || "")
    if (!target) return
    var next = []
    var found = false
    for (var i = 0; i < root.hiddenCalendars.length; i++) {
      var cur = String(root.hiddenCalendars[i])
      if (cur === target) found = true
      else next.push(cur)
    }
    if (!found) next.push(target)
    persistSettings({ hiddenCalendars: next })
  }

  function joinNextMeeting() {
    var url = Agenda.findJoinableMeetingUrl(root.selectedEvents, root.todayEvents, root.travelByKey, root.nowMs)
    if (url) root.openExternalUrl(url)
  }

  function formatSelectedDate(key) {
    var parts = String(key || "").split("-")
    if (parts.length !== 3) return ""
    var d = new Date(parseInt(parts[0], 10), parseInt(parts[1], 10) - 1, parseInt(parts[2], 10), 12)
    if (isNaN(d.getTime())) return ""
    return d.toLocaleDateString(root.labelLocale, "ddd, MMM d").toUpperCase()
  }

  function formatUpcomingBadge(daysAway) {
    if (daysAway === 0) return strings.t("agenda.today")
    if (daysAway === 1) return strings.t("agenda.tomorrow")
    return strings.t("agenda.inDays").arg(Commons.I18n.formatNumber(daysAway))
  }

  function applyCalendarPayload(rawText) {
    var raw = String(rawText || "").trim()
    if (!raw) return
    try {
      var data = JSON.parse(raw)
      if (!data || typeof data !== "object") return
      root.agendaStatus = String(data.status || "ok")
      root.agendaError = String(data.error || "")
      root.calendarCount = Number(data.calendarCount || 0)
      root.calendarsList = Array.isArray(data.calendars) ? data.calendars : []
      root.wecomSyncEnabled = Boolean(data.wecomSyncEnabled)
      var mins = Number(data.refreshMinutes)
      root.refreshMinutes = isFinite(mins) && mins >= 0 ? mins : 15
      if (data.eventsByDate && typeof data.eventsByDate === "object") {
        root.eventsByDate = data.eventsByDate
      } else {
        root.eventsByDate = ({})
      }
      root.lastSyncMs = Date.now()
      root.nowMs = Date.now()
    } catch (e) {
      root.agendaStatus = "error"
      root.agendaError = "Invalid cache data"
    }
  }

  function applyTravelPayload(rawText) {
    var raw = String(rawText || "").trim()
    if (!raw) return
    try {
      var data = JSON.parse(raw)
      if (!data || typeof data !== "object") return
      root.travelOriginLabel = String(data.originLabel || data.origin || "")
      root.travelRoutingProvider = String(data.routingProvider || "")
      root.travelAiDestination = String(data.aiDestination || "")
      var pending = ({})
      if (Array.isArray(data.inProgressKeys)) {
        for (var i = 0; i < data.inProgressKeys.length; i++) {
          pending[String(data.inProgressKeys[i])] = true
        }
      }
      root.travelInProgress = pending
      if (data.items && typeof data.items === "object") {
        root.travelByKey = data.items
      } else {
        root.travelByKey = ({})
      }
    } catch (e) {
      // Keep last valid travel cache on partial/invalid read
    }
  }

  function travelForEvent(ev) {
    if (!ev || !ev.travelKey) return null
    var item = root.travelByKey[String(ev.travelKey)]
    if (!item || typeof item !== "object") return null
    if (item.kind === "none") return null
    return item
  }

  function isTravelPending(ev) {
    if (!ev || !ev.travelKey) return false
    return Boolean(root.travelInProgress[String(ev.travelKey)])
  }

  function sanitizePlain(text, maxLen) {
    var s = String(text || "").replace(/[\u0000-\u001f\u007f]+/g, " ").trim()
    if (maxLen && s.length > maxLen) return s.slice(0, maxLen - 1) + "…"
    return s
  }

  function formatDriveSummary(travel) {
    if (!travel) return ""
    var mins = Number(travel.driveMinutes || 0)
    if (!isFinite(mins) || mins <= 0) return strings.t("travel.openDirections")
    var km = Number(travel.distanceKm || 0)
    var kmText = isFinite(km) && km > 0 ? Commons.I18n.formatNumber(km, 1) : "?"
    var minText = Commons.I18n.formatNumber(Math.round(mins))
    var leaveBy = sanitizePlain(travel.leaveBy, 20)
    if (leaveBy) {
      return strings.t("travel.driveLeave").arg(minText).arg(kmText).arg(leaveBy)
    }
    return strings.t("travel.driveOnly").arg(minText).arg(kmText)
  }

  function formatTravelTooltip(travel) {
    if (!travel) return ""
    var lines = []
    if (root.travelOriginLabel) {
      lines.push(strings.t("travel.from").arg(sanitizePlain(root.travelOriginLabel, 60)))
    }
    var destParts = []
    if (travel.placeName) destParts.push(sanitizePlain(travel.placeName, 60))
    if (travel.address && String(travel.address).indexOf(String(travel.placeName || "")) === -1) {
      destParts.push(sanitizePlain(travel.address, 120))
    } else if (travel.address) {
      destParts = [sanitizePlain(travel.address, 120)]
    }
    if (destParts.length > 0) lines.push(destParts.join(" · "))
    if (travel.routeSummary) {
      lines.push(strings.t("travel.via").arg(sanitizePlain(travel.routeSummary, 80)))
    }
    var buf = Number(travel.bufferMinutes || 0)
    if (isFinite(buf) && buf > 0 && Number(travel.driveMinutes || 0) > 0) {
      lines.push(strings.t("travel.buffer").arg(Commons.I18n.formatNumber(Math.round(buf))))
    }
    if (travel.note) {
      lines.push(sanitizePlain(travel.note, 90))
    }
    if (travel.aiDestination) {
      lines.push(strings.t("travel.aiDestination").arg(sanitizePlain(travel.aiDestination, 80)))
    }
    return lines.join("\n")
  }

  function openExternalUrl(url) {
    var clean = String(url || "").trim()
    if (!/^https:\/\/[^\s<>"'`\\]+$/.test(clean) && !/^wemeet:\/\/page\/inmeeting\?meeting_code=[0-9]{9,11}$/.test(clean)) return
    root.close()
    openUrlProc.command = ["xdg-open", clean]
    openUrlProc.running = true
  }

  function toggleTravelReminder(travelKey) {
    var clean = String(travelKey || "").trim()
    if (!/^[0-9a-fA-F]{8,32}$/.test(clean)) return
    if (reminderToggleProc.running) return
    reminderToggleProc.command = ["python3", root.enrichScriptPath, "--toggle-reminder", clean]
    reminderToggleProc.running = true
  }

  function syncCalendar() {
    if (fetchProc.running) return
    root.agendaFetching = true
    fetchProc.running = true
  }

  function maybeSyncWecom() {
    if (!root.wecomSyncEnabled) return
    if (root.skipNextWecomSync) {
      root.skipNextWecomSync = false
      return
    }
    if (wecomSyncProc.running) return
    wecomSyncProc.running = true
  }

  function openCalendarConfig() {
    root.close()
    editorProc.command = ["omarchy-launch-editor", root.calendarConfigPath]
    editorProc.running = true
  }

  function openGoogleCalendarSettings() {
    root.openExternalUrl("https://calendar.google.com/calendar/u/0/r/settings")
  }

  function moveMonth(delta) {
    var next = Model.stepMonth(viewYear, viewMonth, delta)
    root.viewYear = next.year
    root.viewMonth = next.month
  }

  function moveYear(delta) {
    moveMonth(delta * 12)
  }

  // Applied locally first so the panel redraws on the click itself; the
  // shell.json write comes back through the bar as the same value. With no
  // writable entry (the widget is not in the layout) it stays a session-only
  // preference rather than doing nothing. The host widget builds its own
  // entry when the label format is cycled, so it has to be kept in step or
  // it would write this key straight back out from a stale copy.
  function persistSettings(values) {
    var entry = { id: root.moduleName }
    for (var existing in root.settings) if (existing !== "id") entry[existing] = root.settings[existing]
    for (var key in values) entry[key] = values[key]

    root.settings = entry
    if (root.hostWidget && "settings" in root.hostWidget) root.hostWidget.settings = entry
    if (root.bar && root.bar.shell && typeof root.bar.shell.updateEntryInline === "function")
      root.bar.shell.updateEntryInline(root.moduleName, entry)
  }

  function setWeekStart(day) {
    var next = Model.normalizedWeekStart(day, root.weekStart)
    if (next === root.weekStart) return
    persistSettings({ weekStartDay: Model.weekStartSettingName(next) })
  }

  function startEditingLife() {
    root.editingLife = true
    Qt.callLater(function() {
      var content = panel.loadedContent
      if (!content) return
      var bornField = content.bornField
      var expectancyField = content.expectancyField
      bornField.text = root.birthYear > 0 ? String(root.birthYear) : ""
      expectancyField.text = String(root.lifeExpectancy)
      bornField.selectAll()
      bornField.forceActiveFocus()
    })
  }

  function cancelEditingLife() {
    root.editingLife = false
    Qt.callLater(function() { if (panel.loadedContent) panel.loadedContent.forceActiveFocus() })
  }

  // Shared by both fields: Tab hops to the other one, Enter commits the pair,
  // Escape drops the lot.
  function handleLifeKey(event, other) {
    if (event.key === Qt.Key_Escape) {
      root.cancelEditingLife()
      event.accepted = true
    } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
      root.commitLife()
      event.accepted = true
    } else if (event.key === Qt.Key_Tab || event.key === Qt.Key_Backtab) {
      other.selectAll()
      other.forceActiveFocus()
      event.accepted = true
    }
  }

  // Double-tapping the life bar puts it away again. The expectancy stays in
  // the config so setting a birth year again brings your own number back
  // rather than the default.
  function clearLife() {
    if (root.birthYear <= 0) return
    persistSettings({ birthYear: 0 })
  }

  function commitLife() {
    var content = panel.loadedContent
    if (!content) return
    var bornField = content.bornField
    var expectancyField = content.expectancyField
    var born = Model.parseBirthYear(bornField.text, today.getFullYear())
    var span = Model.parseLifeExpectancy(expectancyField.text)
    if (born !== root.birthYear || span !== root.lifeExpectancy)
      persistSettings({ birthYear: born, lifeExpectancy: span })
    cancelEditingLife()
  }

  function toggleWeekStart() {
    setWeekStart(Model.toggledWeekStart(root.weekStart))
  }

  // English short day names, matching the rest of the interface.
  function weekdayLabel(weekday) {
    return String(labelLocale.dayName(weekday, Locale.ShortFormat)).toUpperCase()
  }

  WallClock {
    id: clock
    step: 60000
    onDateChanged: {
      root.nowMs = clock.date.getTime()
      if (Model.keyForDate(clock.date) === String(root.todayKey)) return
      var followToday = root.viewingCurrentMonth
      var wasSelectedToday = root.selectedKey === root.todayKey
      root.today = clock.date
      if (followToday) root.goToToday()
      else if (wasSelectedToday) root.selectedKey = root.todayKey
    }
  }

  FileView {
    id: calendarCacheFile
    path: root.calendarCachePath
    watchChanges: true
    printErrors: false
    onLoaded: root.applyCalendarPayload(text())
    onFileChanged: reload()
  }

  FileView {
    id: travelCacheFile
    path: root.travelCachePath
    watchChanges: true
    printErrors: false
    onLoaded: root.applyTravelPayload(text())
    onFileChanged: reload()
  }

  Process {
    id: openUrlProc
  }

  Process {
    id: editorProc
  }

  Process {
    id: reminderToggleProc
    onExited: travelCacheFile.reload()
  }

  FileView {
    id: calendarConfigFile
    path: root.calendarConfigPath
    watchChanges: true
    printErrors: false
    onLoaded: Qt.callLater(root.syncCalendar)
    onLoadFailed: Qt.callLater(root.syncCalendar)
    onFileChanged: {
      reload()
      Qt.callLater(root.syncCalendar)
    }
  }

  Process {
    id: fetchProc
    command: ["python3", root.fetchScriptPath]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        root.agendaFetching = false
        var raw = String(text || "").trim()
        if (raw) {
          root.applyCalendarPayload(raw)
          root.maybeSyncWecom()
        } else {
          root.agendaStatus = "error"
          root.agendaError = "Empty response"
        }
      }
    }
    onExited: function(exitCode) {
      root.agendaFetching = false
      if (exitCode !== 0 && root.agendaStatus === "loading") {
        root.agendaStatus = "error"
        root.agendaError = "Exit " + exitCode
      }
    }
  }

  // Optional one-way WeCom -> Google Calendar sync (disabled by default;
  // silently skips when wecom-cli is missing or unauthorized).
  Process {
    id: wecomSyncProc
    command: ["python3", root.syncWecomScriptPath]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var raw = String(text || "").trim()
        if (!raw) return
        try {
          var data = JSON.parse(raw)
          if (data && Number(data.changed || 0) > 0) {
            root.skipNextWecomSync = true
            Qt.callLater(root.syncCalendar)
          }
        } catch (e) {
          // Silent skip on any unexpected output
        }
      }
    }
  }

  // Periodic background refresh runs when at least one calendar or WeCom sync is configured.
  Timer {
    id: syncTimer
    interval: Math.max(60000, root.refreshMinutes * 60000)
    repeat: true
    running: (root.calendarCount > 0 || root.wecomSyncEnabled) && root.refreshMinutes > 0
    onTriggered: root.syncCalendar()
  }

  KeyboardPanel {
    id: panel
    anchorItem: root.anchorItem
    owner: root.barIdentity
    bar: root.bar
    open: root.opened
    // Anchor under the widget rather than the middle of the bar, so the
    // popup follows wherever the widget is placed.
    centerOnBar: false
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(560))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: PanelKeyCatcher {
      id: keyCatcher
      property alias bornField: bornField
      property alias expectancyField: expectancyField
      implicitHeight: calendarColumn.implicitHeight
      anchors.fill: parent
      blocked: root.editingLife
      onMoveRequested: function(dx, dy) {
        if (dx !== 0) root.moveMonth(dx)
        if (dy !== 0) root.moveYear(dy)
      }
      onActivateRequested: root.goToToday()
      onCloseRequested: {
        if (root.activeView !== "month") root.activeView = "month"
        else root.close()
      }
      onTabRequested: function(direction) { root.switchPanel(direction) }
      onTextKey: function(t) {
        if (t === "[") root.moveMonth(-1)
        else if (t === "]") root.moveMonth(1)
        else if (t === "{") root.moveYear(-1)
        else if (t === "}") root.moveYear(1)
        else if (t === "t" || t === "T") { root.activeView = "month"; root.goToToday() }
        else if (t === "w" || t === "W") root.toggleWeekStart()
        else if (t === "r" || t === "R") root.syncCalendar()
        else if (t === "u" || t === "U") root.activeView = (root.activeView === "upcoming" ? "month" : "upcoming")
        else if (t === "s" || t === "S") root.activeView = (root.activeView === "settings" ? "month" : "settings")
        else if (t === "j" || t === "J") root.joinNextMeeting()
      }

      Flickable {
        id: calendarScroll
        anchors.fill: parent
        contentWidth: calendarColumn.width
        contentHeight: calendarColumn.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height || contentWidth > width

        Column {
          id: calendarColumn
          // Never narrower than the grid. The popup width is capped to what
          // the screen allows, and a fixed seven-column grid would otherwise
          // lose its last days off the edge instead of scrolling.
          width: Math.max(calendarScroll.width, gridColumn.width)
          spacing: Style.space(8)

          // ---- Hero: today, centered. Once the view has stepped back
          //      it is also the way home — clicking the date you are
          //      looking for beats hunting for a reset button.
          Item {
            width: parent.width
            height: heroRow.height

            Row {
              id: heroRow
              anchors.horizontalCenter: parent.horizontalCenter
              spacing: Style.space(22)

              Text {
                // Baseline-aligned, not center-aligned: "July 26" carries a
                // descender, so centering the two boxes leaves the icon
                // sitting visibly low against the digits.
                anchors.baseline: heroDate.baseline
                text: "󰃭"
                color: heroMouse.containsMouse
                  ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                  : root.contentForeground
                font.family: root.contentFontFamily
                // Decorative, and deliberately outside the Style.font.*
                // scale. Sized so the glyph reads at the cap height of the
                // date beside it rather than towering over it.
                font.pixelSize: 48
              }

              Text {
                id: heroDate
                textFormat: Text.PlainText
                anchors.verticalCenter: parent.verticalCenter
                text: root.today.toLocaleDateString(root.labelLocale, Commons.I18n.t("clock.dayMonthFormat"))
                color: heroMouse.containsMouse
                  ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                  : root.contentForeground
                font.family: root.contentFontFamily
                font.pixelSize: 52
                font.bold: true
              }
            }

            MouseArea {
              id: heroMouse
              x: heroRow.x
              y: heroRow.y
              width: heroRow.width
              height: heroRow.height
              enabled: !root.viewingCurrentMonth
              hoverEnabled: enabled
              cursorShape: Qt.PointingHandCursor
              onClicked: root.goToToday()

              PanelToolTip {
                visible: heroMouse.containsMouse
                text: Commons.I18n.t("clock.backToToday")
                fontFamily: root.contentFontFamily
              }
            }
          }

          // ---- Year progress, doubling as the rule under the hero:
          //      a plain hairline said nothing, and whole days done
          //      over days in the year says the same thing louder.
          Item {
            width: parent.width
            height: yearBlock.y + yearBlock.height

            Item {
              id: yearBlock
              y: Style.space(6)
              anchors.horizontalCenter: parent.horizontalCenter
              width: gridColumn.width
              height: Math.max(yearLabel.implicitHeight, Style.space(10))

              TapHandler {
                enabled: !root.editingLife
                onDoubleTapped: root.startEditingLife()
              }

              Row {
                visible: root.editingLife
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(10)

                Text {
                  anchors.verticalCenter: parent.verticalCenter
                  text: Commons.I18n.t("clock.born")
                  textFormat: Text.PlainText
                  color: Qt.darker(root.contentForeground, 1.5)
                  font.family: root.contentFontFamily
                  font.pixelSize: Style.font.bodySmall
                  font.letterSpacing: 1
                }

                TextField {
                  id: bornField
                  width: Style.space(70)
                  anchors.verticalCenter: parent.verticalCenter
                  placeholderText: Commons.I18n.t("clock.year")
                  foreground: root.contentForeground
                  font.family: root.contentFontFamily
                  inputMethodHints: Qt.ImhDigitsOnly

                  Keys.onPressed: function(event) { root.handleLifeKey(event, expectancyField) }
                }

                Text {
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.verticalCenterOffset: 0
                  leftPadding: Style.space(6)
                  text: Commons.I18n.t("clock.liveTo")
                  textFormat: Text.PlainText
                  color: Qt.darker(root.contentForeground, 1.5)
                  font.family: root.contentFontFamily
                  font.pixelSize: Style.font.bodySmall
                  font.letterSpacing: 1
                }

                TextField {
                  id: expectancyField
                  width: Style.space(60)
                  anchors.verticalCenter: parent.verticalCenter
                  placeholderText: "90"
                  foreground: root.contentForeground
                  font.family: root.contentFontFamily
                  inputMethodHints: Qt.ImhDigitsOnly

                  Keys.onPressed: function(event) { root.handleLifeKey(event, bornField) }
                }
              }

              Text {
                id: yearLabel
                textFormat: Text.PlainText
                visible: !root.editingLife
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                text: Commons.I18n.formatNumber(root.today.getFullYear())
                color: Qt.darker(root.contentForeground, 1.5)
                font.family: root.contentFontFamily
                font.pixelSize: Style.font.bodySmall
                font.letterSpacing: 1
              }

              Text {
                id: yearPercent
                textFormat: Text.PlainText
                visible: !root.editingLife
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: Commons.I18n.formatNumber(root.yearDonePercent) + "%"
                color: root.contentForeground
                font.family: root.contentFontFamily
                font.pixelSize: Style.font.bodySmall
              }

              Rectangle {
                id: yearTrack
                visible: !root.editingLife
                anchors.left: yearLabel.right
                anchors.right: yearPercent.left
                anchors.leftMargin: Style.space(12)
                anchors.rightMargin: Style.space(12)
                anchors.verticalCenter: parent.verticalCenter
                height: Style.space(6)
                radius: Style.cornerRadius > 0 ? height / 2 : 0
                color: Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.12)

                Rectangle {
                  width: Math.round(parent.width * root.yearDone)
                  height: parent.height
                  radius: parent.radius
                  color: Style.selectedStateColor(root.contentForeground, Commons.Color.accent)

                  Behavior on width { NumberAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic } }
                }
              }
            }
          }

          // ---- Memento mori. Only here once someone has gone looking and
          //      given an age; the same rail as the year above it, measured
          //      against a nominal lifetime.
          Item {
            visible: root.birthYear > 0
            width: parent.width
            height: visible ? lifeBlock.height : 0

            Item {
              id: lifeBlock
              anchors.horizontalCenter: parent.horizontalCenter
              width: gridColumn.width
              height: Math.max(lifeLabel.implicitHeight, Style.space(10))

              Text {
                id: lifeLabel
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                text: Commons.I18n.t("clock.life")
                textFormat: Text.PlainText
                color: Qt.darker(root.contentForeground, 1.5)
                font.family: root.contentFontFamily
                font.pixelSize: Style.font.bodySmall
                font.letterSpacing: 1
              }

              Text {
                id: lifePercent
                textFormat: Text.PlainText
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: Commons.I18n.formatNumber(root.lifeDonePercent) + "%"
                color: root.contentForeground
                font.family: root.contentFontFamily
                font.pixelSize: Style.font.bodySmall
              }

              Rectangle {
                anchors.left: lifeLabel.right
                anchors.right: lifePercent.left
                anchors.leftMargin: Style.space(12)
                anchors.rightMargin: Style.space(12)
                anchors.verticalCenter: parent.verticalCenter
                height: Style.space(6)
                radius: Style.cornerRadius > 0 ? height / 2 : 0
                color: Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.12)

                Rectangle {
                  width: Math.round(parent.width * root.lifeDone)
                  height: parent.height
                  radius: parent.radius
                  color: Style.selectedStateColor(root.contentForeground, Commons.Color.accent)

                  Behavior on width { NumberAnimation { duration: Style.duration(160); easing.type: Easing.OutCubic } }
                }
              }

              TapHandler {
                onDoubleTapped: root.clearLife()
              }

              MouseArea {
                id: lifeMouse
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.NoButton

                PanelToolTip {
                  visible: lifeMouse.containsMouse
                  text: "Memento Mori"
                  fontFamily: root.contentFontFamily
                }
              }
            }
          }

          // ---- View Switcher Bar: MONTH | UPCOMING on left; Today + Settings + Refresh on right.
          Item {
            width: parent.width
            height: viewSwitchRow.height + Style.space(6)

            Item {
              id: viewSwitchRow
              y: Style.space(6)
              anchors.horizontalCenter: parent.horizontalCenter
              width: gridColumn.width
              height: Style.space(26)

              Rectangle {
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: viewPillsRow.implicitWidth + Style.space(4)
                height: Style.space(24)
                radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius + 2) : 0
                color: Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.06)

                Row {
                  id: viewPillsRow
                  anchors.centerIn: parent
                  spacing: Style.space(2)

                  Repeater {
                    model: [
                      { id: "month", label: strings.t("view.month") },
                      { id: "upcoming", label: strings.t("view.upcoming") }
                    ]

                    Rectangle {
                      required property var modelData
                      readonly property bool active: root.activeView === modelData.id
                      width: vpText.implicitWidth + Style.space(16)
                      height: Style.space(20)
                      radius: Style.cornerRadius > 0 ? Math.min(height / 2, Style.cornerRadius) : 0
                      color: active
                        ? Commons.Color.accent
                        : (vpMouse.containsMouse
                            ? Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.08)
                            : "transparent")

                      Text {
                        id: vpText
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: modelData.label
                        color: active ? root.inkForBg(Commons.Color.accent) : Qt.darker(root.contentForeground, 1.35)
                        font.family: root.contentFontFamily
                        font.pixelSize: Style.font.caption
                        font.letterSpacing: 0.8
                        font.bold: active
                      }

                      MouseArea {
                        id: vpMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.activeView = modelData.id
                      }
                    }
                  }
                }
              }

              Row {
                anchors.right: parent.right
                anchors.rightMargin: -Style.space(4)
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(4)

                Rectangle {
                  visible: root.activeView === "month" && (!root.viewingCurrentMonth || root.selectedKey !== root.todayKey)
                  anchors.verticalCenter: parent.verticalCenter
                  width: todayJumpText.implicitWidth + Style.space(14)
                  height: Style.space(20)
                  radius: Style.cornerRadius > 0 ? height / 2 : 0
                  color: todayJumpMouse.containsMouse
                    ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                    : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.08)

                  Text {
                    id: todayJumpText
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: strings.t("agenda.todayJump")
                    color: todayJumpMouse.containsMouse
                      ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                      : root.contentForeground
                    font.family: root.contentFontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }

                  MouseArea {
                    id: todayJumpMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.goToToday()
                  }
                }

                PanelActionButton {
                  anchors.verticalCenter: parent.verticalCenter
                  iconText: "󰒓"
                  tooltipText: strings.t("view.settings")
                  foreground: root.activeView === "settings" ? Commons.Color.accent : root.contentForeground
                  fontFamily: root.contentFontFamily
                  onClicked: root.activeView = (root.activeView === "settings" ? "month" : "settings")
                }

                PanelActionButton {
                  id: topRefreshBtn
                  anchors.verticalCenter: parent.verticalCenter
                  iconText: "󰑐"
                  tooltipText: strings.t("agenda.refresh")
                  foreground: root.contentForeground
                  fontFamily: root.contentFontFamily
                  opacity: root.agendaFetching ? 0.45 : 1.0
                  onClicked: root.syncCalendar()
                }
              }
            }
          }

          // ---- Month grid: week numbers down a gutter on the left, then
          //      the seven day columns. Always six rows, so the popup is
          //      exactly as tall in February as it is in August.
          Item {
            visible: root.activeView === "month"
            width: parent.width
            height: visible ? (gridColumn.y + gridColumn.height) : 0

            WheelHandler {
              onWheel: function(event) {
                var wheel = Util.wheelSteps(root.wheelAccumulator, event.angleDelta.y)
                root.wheelAccumulator = wheel.remainder
                if (wheel.steps !== 0) root.moveMonth(-wheel.steps)
              }
            }

            Column {
              id: gridColumn
              y: Style.space(6)
              anchors.horizontalCenter: parent.horizontalCenter
              spacing: Style.space(3)

              Row {
                id: headerRow
                spacing: root.cellSpacing

                // The week-number heading doubles as the week-start toggle.
                // It is the one control in the panel whose meaning is not
                // self-evident, so it carries a tooltip naming the day the
                // click will switch to.
                Rectangle {
                  width: root.weekColumnWidth
                  height: Style.space(16)
                  radius: Style.cornerRadius
                  color: weekStartMouse.containsMouse
                    ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                    : "transparent"

                  Text {
                    anchors.centerIn: parent
                    textFormat: Text.PlainText
                    text: Commons.I18n.t("clock.weekShort")
                    color: weekStartMouse.containsMouse
                      ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                      : Qt.darker(root.contentForeground, 1.9)
                    font.family: root.contentFontFamily
                    font.pixelSize: Style.font.caption
                    font.letterSpacing: 1
                    font.bold: true
                  }

                  MouseArea {
                    id: weekStartMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.toggleWeekStart()
                  }

                  PanelToolTip {
                    visible: weekStartMouse.containsMouse
                    text: Commons.I18n.t("clock.startWeeksOn").arg(root.nextWeekStartLabel)
                    fontFamily: root.contentFontFamily
                  }
                }

                Item {
                  width: root.gutterWidth
                  height: Style.space(16)
                }

                Repeater {
                  model: root.weekdays

                  Text {
                    textFormat: Text.PlainText
                    required property var modelData
                    width: root.cellWidth
                    height: Style.space(16)
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    text: root.weekdayLabel(modelData)
                    color: Qt.darker(root.contentForeground, 1.5)
                    font.family: root.contentFontFamily
                    font.pixelSize: Style.font.caption
                    font.letterSpacing: 1
                    font.bold: true
                  }
                }
              }

              Repeater {
                model: root.weeks

                Row {
                  required property var modelData
                  spacing: root.cellSpacing

                  Text {
                    textFormat: Text.PlainText
                    width: root.weekColumnWidth
                    height: root.cellHeight
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    text: Commons.I18n.formatNumber(modelData.week)
                    color: Qt.darker(root.contentForeground, 1.9)
                    font.family: root.contentFontFamily
                    font.pixelSize: Style.font.caption
                  }

                  Item {
                    width: root.gutterWidth
                    height: root.cellHeight
                  }

                  Repeater {
                    model: modelData.days

                    Rectangle {
                      required property var modelData
                      readonly property bool isSelected: modelData.key === root.selectedKey
                      readonly property var chips: root.dayChipsForDate(modelData.key)
                      readonly property bool hasEvents: chips.length > 0
                      readonly property string previewText: hasEvents ? root.dayPreviewForDate(modelData.key) : ""

                      width: root.cellWidth
                      height: root.cellHeight
                      radius: Style.cornerRadius > 0 ? Math.max(4, Style.cornerRadius) : Style.space(3)
                      color: isSelected
                        ? Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.08)
                        : (dayMouse.containsMouse
                            ? Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.045)
                            : "transparent")
                      border.width: isSelected ? Style.spacing.hairline : 0
                      border.color: Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.26)

                      // Rounded accent pill behind Today's date number (HEY-style)
                      Rectangle {
                        anchors.horizontalCenter: parent.horizontalCenter
                        y: Style.space(3)
                        width: Math.max(height, dayNumber.implicitWidth + Style.space(12))
                        height: dayNumber.implicitHeight + Style.space(2)
                        radius: height / 2
                        color: modelData.today ? Commons.Color.accent : "transparent"

                        Text {
                          id: dayNumber
                          anchors.centerIn: parent
                          textFormat: Text.PlainText
                          text: Commons.I18n.formatNumber(modelData.day)
                          color: modelData.today
                            ? root.inkForBg(Commons.Color.accent)
                            : (parent.parent.isSelected
                                ? Style.selectedStateColor(root.contentForeground, Commons.Color.accent)
                                : (modelData.inMonth
                                    ? (modelData.weekend ? Qt.darker(root.contentForeground, 1.45) : root.contentForeground)
                                    : Qt.darker(root.contentForeground, 2.2)))
                          font.family: root.contentFontFamily
                          font.pixelSize: Style.font.body
                          font.bold: modelData.today || parent.parent.isSelected
                        }
                      }

                      // Per-calendar pastel count chips under the date number
                      Row {
                        visible: parent.hasEvents
                        anchors.horizontalCenter: parent.horizontalCenter
                        anchors.bottom: parent.bottom
                        anchors.bottomMargin: Style.space(3)
                        spacing: Style.space(2)
                        opacity: modelData.inMonth ? 1.0 : 0.45

                        Repeater {
                          model: parent.parent.chips

                          Rectangle {
                            required property var modelData
                            width: Math.max(Style.space(14), chipLabel.implicitWidth + Style.space(6))
                            height: Style.space(12)
                            radius: Style.space(3)
                            color: modelData.color
                            border.width: Style.spacing.hairline
                            border.color: Qt.rgba(0, 0, 0, 0.10)

                            Text {
                              id: chipLabel
                              anchors.centerIn: parent
                              textFormat: Text.PlainText
                              text: modelData.label
                              color: root.inkForBg(modelData.color)
                              font.family: root.contentFontFamily
                              font.pixelSize: Math.max(9, Style.font.caption - 2)
                              font.bold: true
                            }
                          }
                        }
                      }

                      MouseArea {
                        id: dayMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.selectDay(modelData)
                      }

                      PanelToolTip {
                        visible: dayMouse.containsMouse && Boolean(parent.previewText)
                        implicitWidth: Math.min(implicitContentWidth + leftPadding + rightPadding, Style.space(280))
                        text: parent.previewText
                        fontFamily: root.contentFontFamily
                      }
                    }
                  }
                }
              }
            }

            // Hairline down the week-number gutter, drawn only beside the
            // day rows so it does not cut through the header band. Placed
            // by x, so it follows the rows to the right edge when mirrored.
            Rectangle {
              readonly property real gutterOffset: root.weekColumnWidth + root.cellSpacing + Math.round((root.gutterWidth - width) / 2)
              x: LayoutMirroring.enabled
                ? gridColumn.x + gridColumn.width - gutterOffset - width
                : gridColumn.x + gutterOffset
              y: gridColumn.y + headerRow.height + gridColumn.spacing
              width: Style.spacing.hairline
              height: gridColumn.height - headerRow.height - gridColumn.spacing
              color: root.contentForeground
              opacity: 0.1
            }
          }

          // ---- Month stepping, spanning the grid it drives. The chevrons
          //      sit on the grid's outer bounds, the same edges the year
          //      rail above uses, so the row reads as the panel's other
          //      full-width rail instead of a cluster floating in space.
          //      The label is centered and fixed-width, so it holds still
          //      from "MAY" to "SEPTEMBER".
          Item {
            visible: root.activeView === "month"
            width: parent.width
            height: visible ? monthNav.height : 0

            Item {
              id: monthNav
              anchors.horizontalCenter: parent.horizontalCenter
              width: gridColumn.width
              height: monthLabel.implicitHeight + Style.space(10)

              Text {
                id: monthLabel
                textFormat: Text.PlainText
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.verticalCenter: parent.verticalCenter
                // Fixed width so the chevrons hold still between a
                // "MAY 2026" and a "SEPTEMBER 2026".
                width: Style.space(130)
                horizontalAlignment: Text.AlignHCenter
                text: root.monthYearLabel.toUpperCase()
                color: Qt.darker(root.contentForeground, 1.4)
                font.family: root.contentFontFamily
                font.pixelSize: Style.font.body
                font.letterSpacing: 1
              }

              PanelActionButton {
                // Pulled out by the button's own padding so the glyph, not
                // its hit box, lines up with the "2026" on the year rail.
                anchors.left: parent.left
                anchors.leftMargin: -Style.space(8)
                anchors.verticalCenter: parent.verticalCenter
                // Previous points back along the reading direction.
                iconText: Commons.I18n.rightToLeft ? "󰅂" : "󰅁"
                tooltipText: Commons.I18n.t("clock.previousMonth")
                foreground: root.contentForeground
                fontFamily: root.contentFontFamily
                onClicked: root.moveMonth(-1)
              }

              PanelActionButton {
                anchors.right: parent.right
                anchors.rightMargin: -Style.space(8)
                anchors.verticalCenter: parent.verticalCenter
                iconText: Commons.I18n.rightToLeft ? "󰅁" : "󰅂"
                tooltipText: Commons.I18n.t("clock.nextMonth")
                foreground: root.contentForeground
                fontFamily: root.contentFontFamily
                onClicked: root.moveMonth(1)
              }
            }
          }

          // ---- Agenda: selected day's events from Google Calendar (.ics).
          Item {
            visible: root.activeView === "month"
            width: parent.width
            height: visible ? (agendaBlock.y + agendaBlock.height) : 0

            Column {
              id: agendaBlock
              y: Style.space(4)
              anchors.horizontalCenter: parent.horizontalCenter
              width: gridColumn.width
              spacing: Style.space(8)

              Rectangle {
                width: parent.width
                height: Style.spacing.hairline
                color: root.contentForeground
                opacity: 0.12
              }

              Item {
                width: parent.width
                height: Math.max(agendaHeaderRow.implicitHeight, Style.space(24))

                Row {
                  id: agendaHeaderRow
                  anchors.left: parent.left
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(8)

                  Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    width: selectedDateText.implicitWidth + Style.space(16)
                    height: selectedDateText.implicitHeight + Style.space(6)
                    radius: height / 2
                    color: root.selectedKey === root.todayKey
                      ? Commons.Color.accent
                      : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.10)

                    Text {
                      id: selectedDateText
                      anchors.centerIn: parent
                      textFormat: Text.PlainText
                      text: root.selectedDateLabel
                      color: root.selectedKey === root.todayKey
                        ? root.inkForBg(Commons.Color.accent)
                        : root.contentForeground
                      font.family: root.contentFontFamily
                      font.pixelSize: Style.font.caption
                      font.letterSpacing: 0.8
                      font.bold: true
                    }
                  }

                  Text {
                    visible: root.selectedKey === root.todayKey
                    textFormat: Text.PlainText
                    anchors.verticalCenter: parent.verticalCenter
                    text: strings.t("agenda.today")
                    color: Qt.darker(root.contentForeground, 1.55)
                    font.family: root.contentFontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }

                  Text {
                    visible: root.agendaStatus === "ok" && root.selectedEvents.length > 0
                    textFormat: Text.PlainText
                    anchors.verticalCenter: parent.verticalCenter
                    text: strings.tn("agenda.count", root.selectedEvents.length).arg(Commons.I18n.formatNumber(root.selectedEvents.length))
                    color: Qt.darker(root.contentForeground, 1.85)
                    font.family: root.contentFontFamily
                    font.pixelSize: Style.font.caption
                  }
                }

                Row {
                  anchors.right: parent.right
                  anchors.rightMargin: -Style.space(8)
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(2)

                  PanelActionButton {
                    iconText: "󰏫"
                    tooltipText: strings.t("agenda.openConfig")
                    foreground: root.contentForeground
                    fontFamily: root.contentFontFamily
                    onClicked: root.openCalendarConfig()
                  }
                }
              }

              // Unconfigured setup card
              Rectangle {
                visible: root.agendaStatus === "unconfigured"
                width: parent.width
                height: visible ? setupCol.implicitHeight + Style.space(18) : 0
                radius: Style.cornerRadius
                color: Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.05)
                border.width: Style.spacing.hairline
                border.color: Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.14)

                Column {
                  id: setupCol
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.leftMargin: Style.space(12)
                  anchors.rightMargin: Style.space(12)
                  spacing: Style.space(6)

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    text: strings.t("agenda.setupTitle")
                    color: root.contentForeground
                    font.family: root.contentFontFamily
                    font.pixelSize: Style.font.bodySmall
                    font.bold: true
                  }

                  Text {
                    textFormat: Text.PlainText
                    width: parent.width
                    wrapMode: Text.WordWrap
                    text: strings.t("agenda.setupHint")
                    color: Qt.darker(root.contentForeground, 1.5)
                    font.family: root.contentFontFamily
                    font.pixelSize: Style.font.caption
                  }

                  Row {
                    spacing: Style.space(8)
                    topPadding: Style.space(2)

                    Rectangle {
                      width: editCfgLabel.implicitWidth + Style.space(16)
                      height: editCfgLabel.implicitHeight + Style.space(8)
                      radius: Style.cornerRadius
                      color: editCfgMouse.containsMouse
                        ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                        : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.08)

                      Text {
                        id: editCfgLabel
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: strings.t("agenda.openConfig")
                        color: root.contentForeground
                        font.family: root.contentFontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: true
                      }

                      MouseArea {
                        id: editCfgMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.openCalendarConfig()
                      }
                    }

                    Rectangle {
                      width: openWebLabel.implicitWidth + Style.space(16)
                      height: openWebLabel.implicitHeight + Style.space(8)
                      radius: Style.cornerRadius
                      color: openWebMouse.containsMouse
                        ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                        : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.08)

                      Text {
                        id: openWebLabel
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: strings.t("agenda.openWeb")
                        color: root.contentForeground
                        font.family: root.contentFontFamily
                        font.pixelSize: Style.font.caption
                      }

                      MouseArea {
                        id: openWebMouse
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.openGoogleCalendarSettings()
                      }
                    }
                  }
                }
              }

              // Loading / Error / Empty line
              Text {
                visible: root.agendaStatus === "loading"
                  || (root.agendaStatus === "error" && root.selectedEvents.length === 0)
                  || (root.agendaStatus === "ok" && root.selectedEvents.length === 0)
                width: parent.width
                textFormat: Text.PlainText
                wrapMode: Text.WordWrap
                text: root.agendaStatus === "loading"
                  ? strings.t("agenda.loading")
                  : (root.agendaStatus === "error"
                      ? strings.t("agenda.error").arg(root.agendaError)
                      : strings.t("agenda.noEvents"))
                color: Qt.darker(root.contentForeground, 1.7)
                font.family: root.contentFontFamily
                font.pixelSize: Style.font.bodySmall
                bottomPadding: Style.space(4)
              }

              // Scrollable event list for the selected date
              Flickable {
                visible: root.selectedEvents.length > 0
                width: parent.width
                height: visible ? Math.min(eventsCol.implicitHeight, Style.space(350)) : 0
                contentWidth: width
                contentHeight: eventsCol.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                interactive: contentHeight > height

                Column {
                  id: eventsCol
                  width: parent.width
                  spacing: Style.space(6)

                  Repeater {
                    model: root.selectedEvents

                    Rectangle {
                      id: eventCard
                      required property var modelData
                      readonly property var travel: root.travelForEvent(modelData)
                      readonly property bool travelPending: root.isTravelPending(modelData)
                      readonly property bool isPhysical: Boolean(travel && travel.kind === "physical")
                      readonly property string effectiveMeetingUrl: {
                        if (travel && travel.kind === "online" && travel.meetingUrl) return String(travel.meetingUrl)
                        if (modelData.meetingUrl) return String(modelData.meetingUrl)
                        return ""
                      }
                      readonly property string effectiveMeetingProvider: {
                        if (travel && travel.kind === "online" && travel.placeName) return String(travel.placeName)
                        if (modelData.meetingProvider) return String(modelData.meetingProvider)
                        return "Online"
                      }
                      readonly property bool isOnline: !isPhysical && Boolean(effectiveMeetingUrl)
                      readonly property bool hasMapImage: root.showRouteMaps && isPhysical && Boolean(travel && travel.mapImagePath)
                      readonly property bool isNow: root.isEventOngoing(modelData)
                      readonly property bool isPast: root.isEventPast(modelData)
                      readonly property bool canRemind: !isPast && (isPhysical || isOnline) && Boolean(travel && travel.leaveByIso)
                      readonly property bool reminderArmed: Boolean(travel && travel.reminderArmed)
                      readonly property bool reminderScheduled: Boolean(travel && travel.reminderScheduled)
                      readonly property bool isAllDayPill: Boolean(modelData.allDay) && !isPhysical && !isOnline
                      readonly property color calColor: root.colorForEvent(modelData)
                      readonly property string calColorHex: root.colorForEvent(modelData)
                      readonly property string displayLocation: {
                        if (isPhysical) {
                          var pName = root.sanitizePlain(travel.placeName, 60)
                          var addr = root.sanitizePlain(travel.address, 120)
                          if (pName && addr && addr.indexOf(pName) === -1) return pName + " · " + addr
                          if (addr) return addr
                          if (pName) return pName
                        }
                        if (isOnline) return ""
                        return root.sanitizePlain(modelData.location, 120)
                      }
                      readonly property bool hasSubline: Boolean(displayLocation) || root.calendarCount > 1
                      readonly property string sublineText: {
                        var parts = []
                        if (displayLocation) parts.push(displayLocation)
                        if (root.calendarCount > 1 && modelData.calendar) parts.push(String(modelData.calendar))
                        return parts.join(" · ")
                      }

                      width: eventsCol.width
                      height: isAllDayPill
                        ? Math.max(Style.space(26), allDayPillRow.implicitHeight + Style.space(8))
                        : (cardContentCol.implicitHeight + Style.space(14))
                      radius: isAllDayPill ? height / 2 : Math.max(4, Style.cornerRadius)
                      color: isAllDayPill
                        ? calColor
                        : Qt.rgba(calColor.r, calColor.g, calColor.b, isNow ? 0.20 : 0.12)
                      border.width: isNow ? 2 : (isAllDayPill ? 0 : Style.spacing.hairline)
                      border.color: isNow
                        ? Commons.Color.urgent
                        : Qt.rgba(calColor.r, calColor.g, calColor.b, 0.28)
                      opacity: isPast ? 0.58 : 1.0

                      // HEY-style slim rounded pill for All-Day events
                      Item {
                        id: allDayPillRow
                        visible: eventCard.isAllDayPill
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.leftMargin: Style.space(12)
                        anchors.rightMargin: Style.space(12)
                        height: Math.max(allDayTitleText.implicitHeight, allDayCalText.implicitHeight)

                        Text {
                          id: allDayTitleText
                          anchors.left: parent.left
                          anchors.right: allDayCalText.visible ? allDayCalText.left : parent.right
                          anchors.rightMargin: allDayCalText.visible ? Style.space(8) : 0
                          anchors.verticalCenter: parent.verticalCenter
                          textFormat: Text.PlainText
                          elide: Text.ElideRight
                          text: String(modelData.title || "")
                          color: root.inkForBg(eventCard.calColorHex)
                          font.family: root.contentFontFamily
                          font.pixelSize: Style.font.bodySmall
                          font.bold: true
                        }

                        Text {
                          id: allDayCalText
                          visible: Boolean(modelData.calendar)
                          anchors.right: parent.right
                          anchors.verticalCenter: parent.verticalCenter
                          textFormat: Text.PlainText
                          text: String(modelData.calendar || "")
                          color: root.inkForBg(eventCard.calColorHex)
                          opacity: 0.72
                          font.family: root.contentFontFamily
                          font.pixelSize: Style.font.caption
                        }
                      }

                      Rectangle {
                        visible: !eventCard.isAllDayPill
                        anchors.left: parent.left
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        anchors.margins: Style.space(4)
                        width: Style.space(3)
                        radius: Style.cornerRadius > 0 ? width / 2 : 0
                        color: eventCard.isNow ? Commons.Color.urgent : eventCard.calColor
                      }

                      Column {
                        id: cardContentCol
                        visible: !eventCard.isAllDayPill
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.leftMargin: Style.space(14)
                        anchors.rightMargin: Style.space(10)
                        spacing: Style.space(8)

                        Row {
                          id: eventRow
                          width: parent.width
                          spacing: Style.space(10)

                        Column {
                          width: Style.space(92)
                          spacing: Style.space(3)
                          topPadding: Style.space(2)

                          Text {
                            width: parent.width
                            textFormat: Text.PlainText
                            elide: Text.ElideRight
                            text: modelData.allDay ? strings.t("agenda.allDay") : String(modelData.time || "")
                            color: modelData.allDay
                              ? eventCard.calColor
                              : Qt.darker(root.contentForeground, 1.35)
                            font.family: root.contentFontFamily
                            font.pixelSize: Style.font.caption
                            font.bold: modelData.allDay || eventCard.isNow
                          }

                          Rectangle {
                            visible: eventCard.isNow
                            width: nowBadgeText.implicitWidth + Style.space(10)
                            height: nowBadgeText.implicitHeight + Style.space(2)
                            radius: height / 2
                            color: Commons.Color.urgent

                            Text {
                              id: nowBadgeText
                              anchors.centerIn: parent
                              textFormat: Text.PlainText
                              text: strings.t("agenda.now")
                              color: root.inkForBg(Commons.Color.urgent)
                              font.family: root.contentFontFamily
                              font.pixelSize: Math.max(9, Style.font.caption - 2)
                              font.bold: true
                            }
                          }
                        }

                        Column {
                          id: eventMetaCol
                          width: parent.width - Style.space(92) - parent.spacing
                          spacing: Style.space(3)

                          // Row 1: Title + quick reminder / Google Maps / Directions icons
                          Item {
                            width: parent.width
                            height: Math.max(titleText.implicitHeight, mapActionsRow.height)

                            Text {
                              id: titleText
                              anchors.left: parent.left
                              anchors.right: mapActionsRow.visible ? mapActionsRow.left : parent.right
                              anchors.rightMargin: mapActionsRow.visible ? Style.space(6) : 0
                              anchors.verticalCenter: parent.verticalCenter
                              textFormat: Text.PlainText
                              elide: Text.ElideRight
                              text: String(modelData.title || "")
                              color: root.contentForeground
                              font.family: root.contentFontFamily
                              font.pixelSize: Style.font.bodySmall
                              font.bold: true
                            }

                            Row {
                              id: mapActionsRow
                              visible: canRemind || (isPhysical && Boolean(travel.mapsUrl || travel.directionsUrl))
                              anchors.right: parent.right
                              anchors.verticalCenter: parent.verticalCenter
                              spacing: Style.space(2)

                              Rectangle {
                                visible: canRemind
                                width: Style.space(22)
                                height: Style.space(20)
                                radius: Style.cornerRadius
                                color: remBtnMouse.containsMouse
                                  ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                                  : "transparent"

                                Text {
                                  anchors.centerIn: parent
                                  textFormat: Text.PlainText
                                  text: reminderArmed ? "󰂚" : (reminderScheduled ? "󰂜" : "󰪑")
                                  color: remBtnMouse.containsMouse
                                    ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                                    : (reminderArmed
                                        ? Style.selectedStateColor(root.contentForeground, Commons.Color.accent)
                                        : (reminderScheduled
                                            ? Qt.darker(root.contentForeground, 1.45)
                                            : Qt.darker(root.contentForeground, 2.0)))
                                  font.family: root.contentFontFamily
                                  font.pixelSize: Style.font.bodySmall
                                }

                                MouseArea {
                                  id: remBtnMouse
                                  anchors.fill: parent
                                  hoverEnabled: true
                                  cursorShape: Qt.PointingHandCursor
                                  onClicked: root.toggleTravelReminder(modelData.travelKey)
                                }

                                PanelToolTip {
                                  visible: remBtnMouse.containsMouse
                                  text: isOnline
                                    ? (reminderArmed
                                        ? strings.t("travel.meetingReminderOn").arg(root.sanitizePlain(travel.leaveBy, 20))
                                        : (reminderScheduled
                                            ? strings.t("travel.meetingReminderScheduled").arg(root.sanitizePlain(travel.leaveBy, 20))
                                            : strings.t("travel.meetingReminderOff").arg(root.sanitizePlain(travel.leaveBy, 20))))
                                    : (reminderArmed
                                        ? strings.t("travel.reminderOn").arg(root.sanitizePlain(travel.leaveBy, 20))
                                        : (reminderScheduled
                                            ? strings.t("travel.reminderScheduled").arg(root.sanitizePlain(travel.leaveBy, 20))
                                            : strings.t("travel.reminderOff").arg(root.sanitizePlain(travel.leaveBy, 20))))
                                  fontFamily: root.contentFontFamily
                                }
                              }

                              Rectangle {
                                visible: Boolean(travel && travel.mapsUrl)
                                width: Style.space(22)
                                height: Style.space(20)
                                radius: Style.cornerRadius
                                color: mapsBtnMouse.containsMouse
                                  ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                                  : "transparent"

                                Text {
                                  anchors.centerIn: parent
                                  textFormat: Text.PlainText
                                  text: "󰍎"
                                  color: mapsBtnMouse.containsMouse
                                    ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                                    : Qt.darker(root.contentForeground, 1.6)
                                  font.family: root.contentFontFamily
                                  font.pixelSize: Style.font.bodySmall
                                }

                                MouseArea {
                                  id: mapsBtnMouse
                                  anchors.fill: parent
                                  hoverEnabled: true
                                  cursorShape: Qt.PointingHandCursor
                                  onClicked: root.openExternalUrl(travel.mapsUrl)
                                }

                                PanelToolTip {
                                  visible: mapsBtnMouse.containsMouse
                                  text: strings.t("travel.openMaps")
                                  fontFamily: root.contentFontFamily
                                }
                              }

                              Rectangle {
                                visible: Boolean(travel && travel.directionsUrl)
                                width: Style.space(22)
                                height: Style.space(20)
                                radius: Style.cornerRadius
                                color: dirBtnMouse.containsMouse
                                  ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                                  : "transparent"

                                Text {
                                  anchors.centerIn: parent
                                  textFormat: Text.PlainText
                                  text: "󰇐"
                                  color: dirBtnMouse.containsMouse
                                    ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                                    : Qt.darker(root.contentForeground, 1.6)
                                  font.family: root.contentFontFamily
                                  font.pixelSize: Style.font.bodySmall
                                }

                                MouseArea {
                                  id: dirBtnMouse
                                  anchors.fill: parent
                                  hoverEnabled: true
                                  cursorShape: Qt.PointingHandCursor
                                  onClicked: root.openExternalUrl(travel.directionsUrl)
                                }

                                PanelToolTip {
                                  visible: dirBtnMouse.containsMouse
                                  text: strings.t("travel.openDirections")
                                  fontFamily: root.contentFontFamily
                                }
                              }
                            }
                          }

                          // Row 2: Location / address (clickable to open Google Maps)
                          Item {
                            visible: hasSubline
                            width: parent.width
                            height: visible ? locText.implicitHeight : 0

                            Text {
                              id: locText
                              width: parent.width
                              textFormat: Text.PlainText
                              elide: Text.ElideRight
                              text: sublineText
                              color: (isPhysical && locMouse.containsMouse)
                                ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                                : Qt.darker(root.contentForeground, 1.7)
                              font.family: root.contentFontFamily
                              font.pixelSize: Style.font.caption
                            }

                            MouseArea {
                              id: locMouse
                              anchors.fill: parent
                              enabled: isPhysical && Boolean(travel && travel.mapsUrl)
                              hoverEnabled: true
                              cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                              onClicked: if (travel && travel.mapsUrl) root.openExternalUrl(travel.mapsUrl)
                            }

                            PanelToolTip {
                              visible: locMouse.containsMouse && Boolean(sublineText)
                              implicitWidth: Math.min(implicitContentWidth + leftPadding + rightPadding, Style.space(340))
                              text: sublineText
                              fontFamily: root.contentFontFamily
                            }
                          }

                          // Row 3a: Physical drive navigation strip (click to launch Google Maps directions)
                          Rectangle {
                            visible: isPhysical && Boolean(travel.directionsUrl || travel.driveMinutes > 0)
                            width: Math.min(parent.width, driveRow.implicitWidth + Style.space(12))
                            height: visible ? driveRow.implicitHeight + Style.space(6) : 0
                            radius: Style.cornerRadius
                            color: driveMouse.containsMouse
                              ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                              : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.06)

                            Row {
                              id: driveRow
                              anchors.verticalCenter: parent.verticalCenter
                              anchors.left: parent.left
                              anchors.leftMargin: Style.space(6)
                              spacing: Style.space(5)

                              Text {
                                anchors.verticalCenter: parent.verticalCenter
                                textFormat: Text.PlainText
                                text: "󰄋"
                                color: Style.selectedStateColor(root.contentForeground, Commons.Color.accent)
                                font.family: root.contentFontFamily
                                font.pixelSize: Style.font.caption
                              }

                              Text {
                                anchors.verticalCenter: parent.verticalCenter
                                width: Math.min(implicitWidth, eventMetaCol.width - Style.space(32))
                                textFormat: Text.PlainText
                                elide: Text.ElideRight
                                text: root.formatDriveSummary(travel)
                                color: driveMouse.containsMouse
                                  ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                                  : root.contentForeground
                                font.family: root.contentFontFamily
                                font.pixelSize: Style.font.caption
                                font.bold: true
                              }
                            }

                            MouseArea {
                              id: driveMouse
                              anchors.fill: parent
                              enabled: Boolean(travel && travel.directionsUrl)
                              hoverEnabled: true
                              cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                              onClicked: if (travel && travel.directionsUrl) root.openExternalUrl(travel.directionsUrl)
                            }

                            PanelToolTip {
                              visible: driveMouse.containsMouse
                              implicitWidth: Math.min(implicitContentWidth + leftPadding + rightPadding, Style.space(340))
                              text: root.formatTravelTooltip(travel)
                              fontFamily: root.contentFontFamily
                            }
                          }

                          // Row 3b: Background calculation indicator while worker is running
                          Row {
                            visible: !isPhysical && !isOnline && travelPending
                            spacing: Style.space(5)

                            Text {
                              anchors.verticalCenter: parent.verticalCenter
                              textFormat: Text.PlainText
                              text: "󰅐"
                              color: Qt.darker(root.contentForeground, 1.8)
                              font.family: root.contentFontFamily
                              font.pixelSize: Style.font.caption
                            }

                            Text {
                              anchors.verticalCenter: parent.verticalCenter
                              textFormat: Text.PlainText
                              text: strings.t("travel.calculating")
                              color: Qt.darker(root.contentForeground, 1.8)
                              font.family: root.contentFontFamily
                              font.pixelSize: Style.font.caption
                            }
                          }

                          // Row 3c: Online meeting quick-join pill (Zoom / Meet / Teams)
                          Rectangle {
                            visible: isOnline
                            width: Math.min(parent.width, onlineRow.implicitWidth + Style.space(12))
                            height: visible ? onlineRow.implicitHeight + Style.space(6) : 0
                            radius: Style.cornerRadius
                            color: onlineMouse.containsMouse
                              ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                              : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.06)

                            Row {
                              id: onlineRow
                              anchors.verticalCenter: parent.verticalCenter
                              anchors.left: parent.left
                              anchors.leftMargin: Style.space(6)
                              spacing: Style.space(5)

                              Text {
                                anchors.verticalCenter: parent.verticalCenter
                                textFormat: Text.PlainText
                                text: "󰕧"
                                color: Style.selectedStateColor(root.contentForeground, Commons.Color.accent)
                                font.family: root.contentFontFamily
                                font.pixelSize: Style.font.caption
                              }

                              Text {
                                anchors.verticalCenter: parent.verticalCenter
                                textFormat: Text.PlainText
                                text: strings.t("travel.joinMeeting").arg(root.sanitizePlain(eventCard.effectiveMeetingProvider, 32))
                                color: onlineMouse.containsMouse
                                  ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                                  : root.contentForeground
                                font.family: root.contentFontFamily
                                font.pixelSize: Style.font.caption
                                font.bold: true
                              }
                            }

                            MouseArea {
                              id: onlineMouse
                              anchors.fill: parent
                              hoverEnabled: true
                              cursorShape: Qt.PointingHandCursor
                              onClicked: if (eventCard.effectiveMeetingUrl) root.openExternalUrl(eventCard.effectiveMeetingUrl)
                            }

                            PanelToolTip {
                              visible: onlineMouse.containsMouse
                              implicitWidth: Math.min(implicitContentWidth + leftPadding + rightPadding, Style.space(340))
                              text: root.sanitizePlain(eventCard.effectiveMeetingUrl, 120)
                              fontFamily: root.contentFontFamily
                            }
                          }
                        }
                        }

                        // Route map thumbnail (click to open Google Maps driving navigation)
                        Rectangle {
                          visible: hasMapImage
                          width: parent.width
                          height: visible ? Math.round(parent.width * 300 / 760) : 0
                          clip: true
                          radius: Style.cornerRadius
                          color: Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.08)

                          Image {
                            anchors.fill: parent
                            source: hasMapImage
                              ? ("file://" + String(travel.mapImagePath) + "?v=" + String(travel.mapVersion || 1))
                              : ""
                            fillMode: Image.PreserveAspectCrop
                            asynchronous: true
                            cache: false
                            smooth: true
                            mipmap: true
                          }

                          Rectangle {
                            anchors.fill: parent
                            color: "transparent"
                            radius: Style.cornerRadius
                            border.width: Style.spacing.hairline
                            border.color: mapThumbMouse.containsMouse
                              ? Style.selectedStateColor(root.contentForeground, Commons.Color.accent)
                              : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.18)
                          }

                          Rectangle {
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            anchors.margins: Style.space(6)
                            width: mapHintText.implicitWidth + Style.space(12)
                            height: mapHintText.implicitHeight + Style.space(6)
                            radius: Style.cornerRadius
                            color: Qt.rgba(0.08, 0.10, 0.14, 0.82)
                            opacity: mapThumbMouse.containsMouse ? 1 : 0

                            Behavior on opacity {
                              NumberAnimation { duration: Style.duration(150); easing.type: Easing.OutCubic }
                            }

                            Text {
                              id: mapHintText
                              anchors.centerIn: parent
                              textFormat: Text.PlainText
                              text: strings.t("travel.openMapHint")
                              color: "#ffffff"
                              font.family: root.contentFontFamily
                              font.pixelSize: Style.font.caption
                              font.bold: true
                            }
                          }

                          MouseArea {
                            id: mapThumbMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: if (travel && travel.directionsUrl) root.openExternalUrl(travel.directionsUrl)
                          }

                          PanelToolTip {
                            visible: mapThumbMouse.containsMouse
                            implicitWidth: Math.min(implicitContentWidth + leftPadding + rightPadding, Style.space(340))
                            text: root.formatTravelTooltip(travel)
                            fontFamily: root.contentFontFamily
                          }
                        }
                      }
                    }
                  }
                }
              }
            }
          }

          // ---- UPCOMING view: next 14 days grouped agenda with travel/meeting chips.
          Item {
            visible: root.activeView === "upcoming"
            width: parent.width
            height: visible ? (upcomingBlock.y + upcomingBlock.height) : 0

            Column {
              id: upcomingBlock
              y: Style.space(6)
              anchors.horizontalCenter: parent.horizontalCenter
              width: gridColumn.width
              spacing: Style.space(10)

              Rectangle {
                width: parent.width
                height: Style.spacing.hairline
                color: root.contentForeground
                opacity: 0.12
              }

              Text {
                textFormat: Text.PlainText
                text: strings.t("agenda.upcomingTitle")
                color: Qt.darker(root.contentForeground, 1.4)
                font.family: root.contentFontFamily
                font.pixelSize: Style.font.caption
                font.letterSpacing: 1
                font.bold: true
              }

              Text {
                visible: root.upcomingGroupsList.length === 0
                width: parent.width
                textFormat: Text.PlainText
                text: strings.t("agenda.upcomingEmpty")
                color: Qt.darker(root.contentForeground, 1.7)
                font.family: root.contentFontFamily
                font.pixelSize: Style.font.bodySmall
                bottomPadding: Style.space(8)
              }

              Flickable {
                visible: root.upcomingGroupsList.length > 0
                width: parent.width
                height: visible ? Math.min(upcomingCol.implicitHeight, Style.space(460)) : 0
                contentWidth: width
                contentHeight: upcomingCol.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                interactive: contentHeight > height

                Column {
                  id: upcomingCol
                  width: parent.width
                  spacing: Style.space(12)

                  Repeater {
                    model: root.upcomingGroupsList

                    Column {
                      required property var modelData
                      readonly property string dayKey: String(modelData.dateKey)
                      readonly property int daysAway: Number(modelData.daysAway)
                      width: upcomingCol.width
                      spacing: Style.space(5)

                      Row {
                        spacing: Style.space(8)

                        Rectangle {
                          anchors.verticalCenter: parent.verticalCenter
                          width: upDayText.implicitWidth + Style.space(14)
                          height: upDayText.implicitHeight + Style.space(4)
                          radius: height / 2
                          color: daysAway === 0
                            ? Commons.Color.accent
                            : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.10)

                          Text {
                            id: upDayText
                            anchors.centerIn: parent
                            textFormat: Text.PlainText
                            text: root.formatSelectedDate(dayKey)
                            color: daysAway === 0
                              ? root.inkForBg(Commons.Color.accent)
                              : root.contentForeground
                            font.family: root.contentFontFamily
                            font.pixelSize: Style.font.caption
                            font.bold: true
                          }
                        }

                        Text {
                          anchors.verticalCenter: parent.verticalCenter
                          textFormat: Text.PlainText
                          text: root.formatUpcomingBadge(daysAway)
                          color: daysAway === 0 ? Commons.Color.accent : Qt.darker(root.contentForeground, 1.75)
                          font.family: root.contentFontFamily
                          font.pixelSize: Style.font.caption
                          font.bold: daysAway <= 1
                        }
                      }

                      Repeater {
                        model: modelData.events

                        Rectangle {
                          id: upCard
                          required property var modelData
                          readonly property var tr: root.travelForEvent(modelData)
                          readonly property bool isPhys: Boolean(tr && tr.kind === "physical")
                          readonly property string mtgUrl: (tr && tr.kind === "online" && tr.meetingUrl)
                            ? String(tr.meetingUrl)
                            : String(modelData.meetingUrl || "")
                          readonly property bool isNowEv: root.isEventOngoing(modelData)
                          readonly property bool isPastEv: root.isEventPast(modelData)
                          readonly property color cCol: root.colorForEvent(modelData)

                          width: parent.width
                          height: upRowCol.implicitHeight + Style.space(12)
                          radius: Math.max(4, Style.cornerRadius)
                          color: upMouse.containsMouse
                            ? Qt.rgba(cCol.r, cCol.g, cCol.b, 0.22)
                            : Qt.rgba(cCol.r, cCol.g, cCol.b, 0.12)
                          border.width: isNowEv ? 2 : Style.spacing.hairline
                          border.color: isNowEv
                            ? Commons.Color.urgent
                            : Qt.rgba(cCol.r, cCol.g, cCol.b, 0.28)
                          opacity: isPastEv ? 0.56 : 1.0

                          Rectangle {
                            anchors.left: parent.left
                            anchors.top: parent.top
                            anchors.bottom: parent.bottom
                            anchors.margins: Style.space(4)
                            width: Style.space(3)
                            radius: Style.cornerRadius > 0 ? width / 2 : 0
                            color: isNowEv ? Commons.Color.urgent : cCol
                          }

                          Column {
                            id: upRowCol
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            anchors.leftMargin: Style.space(14)
                            anchors.rightMargin: Style.space(10)
                            spacing: Style.space(3)

                            Row {
                              width: parent.width
                              spacing: Style.space(8)

                              Text {
                                width: Style.space(84)
                                anchors.verticalCenter: parent.verticalCenter
                                textFormat: Text.PlainText
                                elide: Text.ElideRight
                                text: modelData.allDay ? strings.t("agenda.allDay") : String(modelData.time || "")
                                color: modelData.allDay ? cCol : Qt.darker(root.contentForeground, 1.35)
                                font.family: root.contentFontFamily
                                font.pixelSize: Style.font.caption
                                font.bold: modelData.allDay || isNowEv
                              }

                              Text {
                                width: parent.width - Style.space(84) - parent.spacing - (upQuickAction.visible ? upQuickAction.width + parent.spacing : 0)
                                anchors.verticalCenter: parent.verticalCenter
                                textFormat: Text.PlainText
                                elide: Text.ElideRight
                                text: String(modelData.title || "")
                                color: root.contentForeground
                                font.family: root.contentFontFamily
                                font.pixelSize: Style.font.bodySmall
                                font.bold: true
                              }

                              Rectangle {
                                id: upQuickAction
                                visible: Boolean(mtgUrl) || (isPhys && Boolean(tr && tr.directionsUrl))
                                anchors.verticalCenter: parent.verticalCenter
                                width: Style.space(22)
                                height: Style.space(20)
                                radius: Style.cornerRadius
                                color: upActMouse.containsMouse
                                  ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                                  : "transparent"

                                Text {
                                  anchors.centerIn: parent
                                  textFormat: Text.PlainText
                                  text: mtgUrl ? "󰕧" : "󰇐"
                                  color: Style.selectedStateColor(root.contentForeground, Commons.Color.accent)
                                  font.family: root.contentFontFamily
                                  font.pixelSize: Style.font.bodySmall
                                }

                                MouseArea {
                                  id: upActMouse
                                  anchors.fill: parent
                                  hoverEnabled: true
                                  cursorShape: Qt.PointingHandCursor
                                  onClicked: root.openExternalUrl(mtgUrl || tr.directionsUrl)
                                }
                              }
                            }

                            Text {
                              visible: isPhys && tr.driveMinutes > 0
                              width: parent.width
                              leftPadding: Style.space(92)
                              textFormat: Text.PlainText
                              elide: Text.ElideRight
                              text: "󰄋 " + root.formatDriveSummary(tr)
                              color: Style.selectedStateColor(root.contentForeground, Commons.Color.accent)
                              font.family: root.contentFontFamily
                              font.pixelSize: Style.font.caption
                              font.bold: true
                            }
                          }

                          MouseArea {
                            id: upMouse
                            anchors.fill: parent
                            z: -1
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.jumpToDateKey(dayKey)
                          }
                        }
                      }
                    }
                  }
                }
              }
            }
          }

          // ---- SETTINGS view: UI toggles persisted in shell.json + live integration status.
          Item {
            visible: root.activeView === "settings"
            width: parent.width
            height: visible ? (settingsBlock.y + settingsBlock.height) : 0

            Column {
              id: settingsBlock
              y: Style.space(6)
              anchors.horizontalCenter: parent.horizontalCenter
              width: gridColumn.width
              spacing: Style.space(12)

              Rectangle {
                width: parent.width
                height: Style.spacing.hairline
                color: root.contentForeground
                opacity: 0.12
              }

              Text {
                textFormat: Text.PlainText
                text: strings.t("settings.title")
                color: Qt.darker(root.contentForeground, 1.4)
                font.family: root.contentFontFamily
                font.pixelSize: Style.font.caption
                font.letterSpacing: 1
                font.bold: true
              }

              // Toggle: Show next event / departure pill in top bar
              Rectangle {
                width: parent.width
                height: Style.space(34)
                radius: Style.cornerRadius
                color: barPillRowMouse.containsMouse
                  ? Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.09)
                  : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.05)

                Text {
                  anchors.left: parent.left
                  anchors.leftMargin: Style.space(12)
                  anchors.verticalCenter: parent.verticalCenter
                  textFormat: Text.PlainText
                  text: strings.t("settings.barPill")
                  color: root.contentForeground
                  font.family: root.contentFontFamily
                  font.pixelSize: Style.font.bodySmall
                }

                Rectangle {
                  anchors.right: parent.right
                  anchors.rightMargin: Style.space(12)
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.space(34)
                  height: Style.space(18)
                  radius: height / 2
                  color: root.showBarEventPill
                    ? Commons.Color.accent
                    : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.20)

                  Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    x: root.showBarEventPill ? (parent.width - width - Style.space(2)) : Style.space(2)
                    width: Style.space(14)
                    height: Style.space(14)
                    radius: width / 2
                    color: root.showBarEventPill ? root.inkForBg(Commons.Color.accent) : root.contentForeground
                  }
                }

                MouseArea {
                  id: barPillRowMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.persistSettings({ showBarEventPill: !root.showBarEventPill })
                }
              }

              // Bar lookahead window selector
              Item {
                visible: root.showBarEventPill
                width: parent.width
                height: Style.space(28)

                Text {
                  anchors.left: parent.left
                  anchors.leftMargin: Style.space(4)
                  anchors.verticalCenter: parent.verticalCenter
                  textFormat: Text.PlainText
                  text: strings.t("settings.barLead")
                  color: Qt.darker(root.contentForeground, 1.45)
                  font.family: root.contentFontFamily
                  font.pixelSize: Style.font.caption
                }

                Row {
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(4)

                  Repeater {
                    model: [
                      { mins: 30, label: "30m" },
                      { mins: 60, label: "1h" },
                      { mins: 180, label: "3h" },
                      { mins: 0, label: strings.t("settings.barLeadToday") }
                    ]

                    Rectangle {
                      required property var modelData
                      readonly property bool selected: root.barPillLeadMinutes === modelData.mins
                      width: leadLbl.implicitWidth + Style.space(14)
                      height: Style.space(22)
                      radius: height / 2
                      color: selected
                        ? Commons.Color.accent
                        : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.08)

                      Text {
                        id: leadLbl
                        anchors.centerIn: parent
                        textFormat: Text.PlainText
                        text: modelData.label
                        color: selected ? root.inkForBg(Commons.Color.accent) : root.contentForeground
                        font.family: root.contentFontFamily
                        font.pixelSize: Style.font.caption
                        font.bold: selected
                      }

                      MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.persistSettings({ barPillLeadMinutes: modelData.mins })
                      }
                    }
                  }
                }
              }

              // Toggle: Show route map thumbnails
              Rectangle {
                width: parent.width
                height: Style.space(34)
                radius: Style.cornerRadius
                color: routeMapRowMouse.containsMouse
                  ? Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.09)
                  : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.05)

                Text {
                  anchors.left: parent.left
                  anchors.leftMargin: Style.space(12)
                  anchors.verticalCenter: parent.verticalCenter
                  textFormat: Text.PlainText
                  text: strings.t("settings.routeMaps")
                  color: root.contentForeground
                  font.family: root.contentFontFamily
                  font.pixelSize: Style.font.bodySmall
                }

                Rectangle {
                  anchors.right: parent.right
                  anchors.rightMargin: Style.space(12)
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.space(34)
                  height: Style.space(18)
                  radius: height / 2
                  color: root.showRouteMaps
                    ? Commons.Color.accent
                    : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.20)

                  Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    x: root.showRouteMaps ? (parent.width - width - Style.space(2)) : Style.space(2)
                    width: Style.space(14)
                    height: Style.space(14)
                    radius: width / 2
                    color: root.showRouteMaps ? root.inkForBg(Commons.Color.accent) : root.contentForeground
                  }
                }

                MouseArea {
                  id: routeMapRowMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.persistSettings({ showRouteMaps: !root.showRouteMaps })
                }
              }

              // Per-calendar visibility toggles
              Column {
                visible: root.calendarsList.length > 0
                width: parent.width
                spacing: Style.space(6)

                Text {
                  textFormat: Text.PlainText
                  text: strings.t("settings.calendars")
                  color: Qt.darker(root.contentForeground, 1.45)
                  font.family: root.contentFontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }

                Repeater {
                  model: root.calendarsList

                  Rectangle {
                    required property var modelData
                    readonly property bool hidden: root.isCalendarHidden(modelData.name)
                    width: parent.width
                    height: Style.space(30)
                    radius: Style.cornerRadius
                    color: calToggleMouse.containsMouse
                      ? Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.09)
                      : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.05)

                    Row {
                      anchors.left: parent.left
                      anchors.leftMargin: Style.space(10)
                      anchors.verticalCenter: parent.verticalCenter
                      spacing: Style.space(8)

                      Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        width: Style.space(10)
                        height: Style.space(10)
                        radius: width / 2
                        color: modelData.color || Commons.Color.accent
                        opacity: hidden ? 0.3 : 1.0
                      }

                      Text {
                        anchors.verticalCenter: parent.verticalCenter
                        textFormat: Text.PlainText
                        text: String(modelData.name || "")
                        color: root.contentForeground
                        opacity: hidden ? 0.45 : 1.0
                        font.family: root.contentFontFamily
                        font.pixelSize: Style.font.bodySmall
                      }
                    }

                    Text {
                      anchors.right: parent.right
                      anchors.rightMargin: Style.space(12)
                      anchors.verticalCenter: parent.verticalCenter
                      textFormat: Text.PlainText
                      text: hidden ? "󰄱" : "󰱒"
                      color: hidden ? Qt.darker(root.contentForeground, 1.8) : Commons.Color.accent
                      font.family: root.contentFontFamily
                      font.pixelSize: Style.font.body
                    }

                    MouseArea {
                      id: calToggleMouse
                      anchors.fill: parent
                      hoverEnabled: true
                      cursorShape: Qt.PointingHandCursor
                      onClicked: root.toggleCalendarHidden(modelData.name)
                    }
                  }
                }
              }

              // Read-only integration status card (origin, routing, AI destination, WeCom)
              Rectangle {
                width: parent.width
                height: statusCol.implicitHeight + Style.space(18)
                radius: Style.cornerRadius
                color: Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.04)
                border.width: Style.spacing.hairline
                border.color: Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.12)

                Column {
                  id: statusCol
                  anchors.left: parent.left
                  anchors.right: parent.right
                  anchors.verticalCenter: parent.verticalCenter
                  anchors.leftMargin: Style.space(12)
                  anchors.rightMargin: Style.space(12)
                  spacing: Style.space(5)

                  Text {
                    textFormat: Text.PlainText
                    text: strings.t("settings.status")
                    color: Qt.darker(root.contentForeground, 1.45)
                    font.family: root.contentFontFamily
                    font.pixelSize: Style.font.caption
                    font.bold: true
                  }

                  Repeater {
                    model: [
                      { label: strings.t("settings.origin"), value: root.travelOriginLabel || "—" },
                      { label: strings.t("settings.routing"), value: root.travelRoutingProvider === "google_routes" ? "Google Routes API" : (root.travelRoutingProvider ? "OSRM" : "—") },
                      { label: strings.t("settings.ai"), value: root.travelAiDestination || strings.t("settings.off") },
                      { label: strings.t("settings.wecom"), value: root.wecomSyncEnabled ? strings.t("settings.on") : strings.t("settings.off") }
                    ]

                    Item {
                      required property var modelData
                      width: parent.width
                      height: Math.max(stKey.implicitHeight, stVal.implicitHeight)

                      Text {
                        id: stKey
                        anchors.left: parent.left
                        textFormat: Text.PlainText
                        text: modelData.label
                        color: Qt.darker(root.contentForeground, 1.6)
                        font.family: root.contentFontFamily
                        font.pixelSize: Style.font.caption
                      }

                      Text {
                        id: stVal
                        anchors.right: parent.right
                        width: Math.min(implicitWidth, parent.width * 0.65)
                        horizontalAlignment: Text.AlignRight
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        text: root.sanitizePlain(modelData.value, 64)
                        color: root.contentForeground
                        font.family: root.contentFontFamily
                        font.pixelSize: Style.font.caption
                      }
                    }
                  }
                }
              }

              // Edit calendar.json button
              Rectangle {
                width: editJsonLbl.implicitWidth + Style.space(22)
                height: Style.space(28)
                radius: Style.cornerRadius
                color: editJsonMouse.containsMouse
                  ? Style.hoverFillFor(root.contentForeground, Commons.Color.accent)
                  : Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.08)

                Text {
                  id: editJsonLbl
                  anchors.centerIn: parent
                  textFormat: Text.PlainText
                  text: "󰏫  " + strings.t("settings.editJson")
                  color: editJsonMouse.containsMouse
                    ? Style.hoverStateColor(root.contentForeground, Commons.Color.accent)
                    : root.contentForeground
                  font.family: root.contentFontFamily
                  font.pixelSize: Style.font.caption
                  font.bold: true
                }

                MouseArea {
                  id: editJsonMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.openCalendarConfig()
                }
              }
            }
          }
        }
      }
    }
  }
}
