# The data room on phones (spec, 14 Nov 2026)

Ram, 14 Nov: every section's UI and UX adapted to the phone, iPhone users first, then Android, each
matching what people on that platform expect from production apps. Research behind this:
`~/Work/surge-dataroom-briefs/phone-research.md` (Apple HIG, Material 3, Slack, Linear, Dropbox,
Excel, Acrobat). The audit of today's build at 390 px is in `~/Work/surge-dataroom-ui/phone-audit/`:
nothing adapts yet (rail eats 64 px, room tabs run off screen, side columns cut off, tables squeeze).

## 0. Ground rules

- **Desktop does not change.** Phone layout lives behind one breakpoint: `@media (max-width: 760px)`
  in CSS and `usePhone()` in React (ui.tsx: a matchMedia hook on the same query, so both agree).
  Tablets and iPad (761 px and up) keep the desktop layout with the rail folded.
- **Same product, same rules.** Surge colours, category colours --c0..--c7, red only for destructive,
  blocked or overdue, Noto Sans, the 5-step type scale, weights 400/500/600, no banners, no pill
  highlights, no side bars, 220 ms motion, `prefers-reduced-motion` honoured. Selection by weight and
  neutral fill, tabs by underline. No em dashes in any text.
- **Same data and permissions.** The phone never shows anything the server did not already compute
  for this person. No new API unless a section below names it.
- **One design for both platforms.** iPhone conventions first; Android differs only where noted.
  No platform sniffing except the install hint (section 14). Feature-detect everything else.
- **Hit areas 44 x 44 px minimum** (rows 52 to 60 px). `:active` feedback on everything tappable
  (neutral fill, 120 ms), no hover-only controls, no tooltips as the only label.
- **Inputs are 16 px** on phone (Safari zooms the page into anything smaller).
- **Only what is needed is open (Ram, 14 Nov).** On a phone people come to do one thing: read a
  file, answer a request, reply to a question, check who did what. Each screen shows that job and
  nothing else at first. Everything else is gathered in one place and opened on demand:
  - **One `⋯` per screen** in the nav bar holds every secondary action of that screen (room
    actions, Import, Export, Preview as, Versions, Compare). No rows of buttons on a phone.
  - **One filter button** per list opens a filter Sheet (status, owner, section, firm, type, date),
    with the active count on the button ("Filter · 2"). Only the single most used filter stays on
    screen, as a segmented control.
  - **Settings in one place.** Room settings, alerts ("Email me"), roles, the person's own account,
    theme and install live under Settings (staff) or Account (buyers), never scattered on other
    screens. Each settings page shows its few main fields open; advanced ones sit under a
    collapsed "More options" disclosure.
  - **Disclosure, not walls of content.** Long sections collapse to their heading and a one-line
    summary ("Access · 4 firms, 2 with Edit") with a chevron; tap to expand, state remembered per
    screen. Details pages open with the essentials and keep history, activity, versions and
    metadata in collapsed groups.
  - **Pick from a list, do not lay out every option.** Choices of more than three (scope, level,
    role, stage, folder) are a single row showing the current value that opens an action sheet or a
    picker. Two or three options can be a segmented control.
  - Counts and Clamp at 3 still apply; "Show more" pushes the full list on phone.
- **Back is the browser history.** Every pushed page and every sheet adds a history entry, so iOS
  swipe-back, the Android back gesture and the back button all close the top sheet first, then pop
  the page. Never trap back; never leave the app on the first back press inside a room.

## 1. App frame

```
 status bar (safe area top)
 ┌──────────────────────────────┐
 │ ‹ Rooms        Project Cedar ⋯│  nav bar 44 px, title centred when scrolled
 │ Project Cedar                 │  large title 28/600, collapses into the nav bar on scroll
 │ …content, scrolls…            │
 ├──────────────────────────────┤
 │ ▣ Overview ▤ Files ☑ Requests │  tab bar 49 px + safe-area-inset-bottom
 │ ◌ Q&A  ⋯ More                 │  icon 24, label 11/500, active = ink + 600, others ink-3
 └──────────────────────────────┘
```

- `viewport-fit=cover`, `100dvh` frame, `env(safe-area-inset-*)` on bars, body background fills
  the insets. `overscroll-behavior: none` on the frame (no page bounce exposing the background),
  `contain` on scroll areas and sheets.
- The desktop rail, the doc tab strip and the room's centred tab row are **not rendered** on phone.
- **Nav bar:** back chevron with the parent's name (never the word "Back"), title, at most two
  icon actions on the right. Translucent white with backdrop blur when content scrolls under it
  (iOS look), hairline at the bottom only after scrolling.
- **Large title** on top-level pages (Rooms, a room's section roots, Settings); pushed pages use the
  small centred title only.
- **Tab bar, outside a room** (the app level):
  staff: Rooms, Questions (badge = waiting), Trace (when allowed), Settings.
  buyers: Home, Questions (their open threads), Account.
- **Tab bar, inside a room** (the room level), replacing the app bar. The back chevron "Rooms" or
  "Home" in the nav bar leaves the room.
  staff: Overview, Files, Requests, Q&A, More. More is a large-title list: People, Access, Activity,
  Settings, each with its count or dot, plus the room's Actions (Upload, Invite, Preview as).
  buyers: Files, Requests (when they have any), Questions. No More, nothing disabled is shown.
- Badges: numbers in a small navy dot on the icon's top-right, never red unless overdue.
- The tab bar hides on pushed full-screen pages: the viewer, a thread, a request, the share sheet.

## 2. Sheets, menus, dialogs, toasts (shared components, ui.tsx)

- **`<Sheet>`**: bottom sheet with a grabber (36 x 5, ink-4), detents `medium` (about 50 percent)
  and `large` (top at safe-area + 12 px), drag to resize and swipe down to dismiss with velocity,
  backdrop dims to 40 percent, 16 px top corners, history entry (back closes it). Title row: Cancel
  left, title centre, primary (Done, Save, Share) right, iOS style. Unsaved input: swipe-down asks
  before dismissing. When a field takes focus the sheet goes to `large` and the content scrolls
  above the keyboard (visualViewport).
- **Menus** (every `MenuButton`, every `⋯`): on phone they open as an action sheet: a Sheet with
  rows 52 px, icon + label, destructive rows red at the bottom, Cancel as a separate block (iOS).
  Never a popover on phone.
- **Confirm dialogs** (delete, revoke, unpublish): centred alert, two buttons side by side,
  destructive one red. Never full screen.
- **Desktop dialogs** (Share, Invite, New room, Import, Version compare pick): become `large`
  Sheets on phone with the same content in one column.
- **Toasts**: above the tab bar, full width minus 16 px gutters, swipe to dismiss.
- **Uploads panel**: a compact pill above the tab bar ("Uploading 3 of 5"), tap opens it as a Sheet.

## 3. Sign-in

- One code field: `type="text" inputmode="numeric" autocomplete="one-time-code" pattern="\d{6}"
  maxlength="6"`, 16 px+, wide letter spacing so it reads like six boxes. Paste strips non-digits,
  submits at six digits. Shows where the code went; Resend unlocks after 30 s.
- Email field `type="email" autocomplete="email" autocapitalize="off" enterkeyhint="go"`.
- WebOTP only when `"OTPCredential" in window` (Android, SMS only, does nothing for email today).
- The surge logo and the form sit in the upper third so the keyboard never covers the button.

## 4. Rooms / Home (app level)

- Large title, search field under it (revealed by pulling down on iOS, always shown is fine too).
- Rooms as rows: room tile (category colour), name, one line "Deal room · 11 files · 4 waiting".
  New room: `+` in the nav bar (staff).
- Recent files: rows with TypeIcon, MidName, room · folder · time. Starred below. Each list Clamped
  to 3 with the existing Show more.
- Buyers: "Welcome, Morgan" stays, their rooms, recent files.

## 5. Overview (room, staff)

- Open on phone: 1 Needs attention, 2 Requests by bidder (one row per bidder, progress and
  overdue). Collapsed below, each a heading with a one-line summary: Recent activity, Files waiting,
  Numbers (the tiles, 2 x 2 when expanded), Firms and groups. The left record card (room facts)
  becomes a "Room details" row that pushes a page; the right association cards fold into the
  collapsed groups above. Room actions (Upload, Invite, Comment, Preview as) are in the nav bar `⋯`.
- Each card is a full-width sheet section (no side-by-side), Clamp at 3 stays.

## 6. Files (room)

- **Drill-down, not a tree.** Room root lists folders then files. Tapping a folder pushes it; the
  nav bar back says the parent's name. Folder numbering (1.1) stays.
- **Row 60 px:** TypeIcon 28, MidName on line 1 (14/500), line 2 13 ink-3 "12 Nov · 2.4 MB · 4 pages"
  plus status words for staff (Unpublished, Checking). `⋯` button 44 px on the right opens the
  file's action sheet (Open, Share, Details, Versions, Move, Rename, Unpublish, Delete as allowed).
- **Tap a file:** opens the viewer (section 7). **Details** is a Sheet (medium: name, pages, size,
  updated, version, who can see it; large: activity, comments).
- **Search:** field under the large title, current folder by default with an "Entire room" scope
  chip. Results as file rows with the folder path on line 2.
- **Select** (staff): "Select" in the nav bar enters select mode, checkboxes left, a bottom action
  bar replaces the tab bar (Share, Move, Download where allowed, Delete). Long-press a row also
  enters select mode (Android users expect it, harmless on iOS).
- **Upload** (staff, files.upload): `+` in the nav bar opens an action sheet: Upload files,
  New folder. No camera or scan option (documents only). No floating button.
- Duplicates list and Seller uploads stay as rows at the bottom of the root.

## 7. Viewer (PDF pages, Office as PDF, images)

- Full-screen push, tab bar hidden, nav bar: back, file name (MidName), `⋯` (Details, Share for
  staff, Versions, Compare where allowed, Comments).
- Pages at **fit width**, `devicePixelRatio`-aware sizes (request the existing page size nearest
  to width x dpr, never larger), lazily loaded with the existing IntersectionObserver.
- **Pinch zoom** to 4x and **double-tap** toggles fit and 2x, implemented on the pages container
  (CSS transform during the gesture, re-render at the new width when it ends). The browser's own
  page zoom stays enabled (accessibility).
- Chrome hides on scroll down, any tap shows it. A page pill "7 / 42" stays visible at the bottom,
  tapping it opens the thumbnails as a large Sheet.
- Comments and page notes: a Sheet, not a side panel.
- **Watermark and marks unchanged**: already server-side in the page images. Long-press save is
  discouraged on the page images: `-webkit-touch-callout: none`, `user-select: none`,
  `draggable=false`, `contextmenu` prevented. These are deterrents; the protection is the per-person
  mark, which survives a screenshot (Trace).
- Buyers: no download, print or copy, as on desktop.

## 8. Spreadsheet viewer (SheetView)

- Full-screen push like the viewer. Frozen header row and first column (already in SheetView),
  two-finger pinch zoom mapped onto the existing zoom steps, one-finger pan both ways.
- Sheet switcher: the sheet name in a bottom bar (Excel puts sheet tabs at the bottom) that opens a
  Sheet listing all sheets. Zoom menu moves into `⋯` (Fit width, 50 to 200 percent).

## 9. Requests

- **List:** grouped by bidder (staff) then section; group headers sticky. Row: "1.2" + title (two
  lines max), line 2 StatusIcon + status word, due date (red only when overdue), owner avatar, file
  count. Bidder header: FirmIcon, name, "3 of 18", plain progress bar.
- Filters (All, Open, In progress, Submitted, Completed) as a horizontally scrolling segmented row
  under the large title; Owner and Section filters in a filter Sheet from the nav bar.
- **Request:** push page (not the side panel): title, status, owner, due, linked files (tap opens
  the viewer), the conversation with the composer at the bottom (section 10), history under a
  disclosure. Accept / Reopen as a bottom action bar for buyers on Submitted rows.
- Import and Export: in More of the nav bar `⋯`, staff only; Import's column mapping is a
  full-screen sheet with one column per step.

## 10. Questions / Comments / Inbox

- List: rows with avatar, name · firm, two-line question, where (file, page) on line 3, time and
  unread dot right. Segmented: Open, Resolved, All (and Needs reply, Mine for staff in a filter
  sheet). Ask / New: compose button in the nav bar.
- **Thread:** push page, tab bar hidden, flex column at `100dvh`, messages scroll, composer in
  normal flow at the bottom with the safe-area inset, follows `visualViewport` so it sits on the
  keyboard. Never `position: fixed`. Send is a labelled 44 px button. Internal (Surge only)
  replies keep their existing marker.

## 11. People, Access, Activity (room, staff, under More)

- **People:** firm sections (FirmIcon, name, "2 people · 5 files in 3 folders · ends 27 Dec").
  Person rows (avatar, name, email). Firm `⋯`: What they see, Invite to this group, Change end date.
  Invite: `+` in the nav bar opens the Invite sheet.
- **Access:** no grid. Firm-first list: each firm pushes a page of folders, each folder row showing
  the level (None, View, Edit) and tapping opens an action sheet of levels (with the scope options
  from the share scope work). A second segmented view "By folder" lists folders, each pushing its
  firms. Same data, two entry points.
- **Activity:** day section headers, one row per event (icon in its category colour, "Morgan Ellis
  opened QoE summary, p. 4", time right). Filters in a filter Sheet. Infinite scroll as today.

## 12. Settings (room and app), Trace

- Settings: a large-title list of sections (iOS Settings pattern), each pushes its page; forms
  one column, 14 px inputs (iOS gets maximum-scale=1 at boot so focus does not zoom), segmented controls full width, Save in the nav bar when there are
  changes. Roles: list, each role pushes its permission toggles (switches, not checkboxes).
- **Trace a leak:** one column: Room, Document, a large "Choose an image" button (the photo library
  or files picker on phones: `accept="image/*"`), the image, then the result card. The limits table
  becomes a list of rows (kind of leak, outcome under it). Fixes today's overlapping text.

## 13. Share, links, link page

- Share sheet (large): people search, the people-with-access rows, scope (the three file / two
  folder options) as an action sheet, level, end date with the native date picker
  (`type="date"`), Share in the nav bar. Share by link: the same sheet's second segment; Copy link
  uses the Clipboard API, and on phones also offers `navigator.share` when present.
- The public link page (`#/l/...`) gets the same phone layout as sign-in.

## 14. Engineering

- **Code splitting:** `React.lazy` for Viewer, SheetView, Compare, Editor, Trace, Settings pages,
  Requests import, Activity. Target: the first load on a phone under 250 KB gzipped JS (today the
  main chunk alone is 178 KB gzipped plus the editors pulled in). Measure before and after.
- **Static asset caching:** a small service worker that caches only the hashed `/assets/*` and
  `/fonts/*` (cache first) and the app shell `index.html` (network first). API responses are never
  cached by it (they are no-store). It must never serve stale data and must be removable with one
  deploy (versioned, `skipWaiting`, clears old caches).
- **Installable:** `manifest.webmanifest` (name "Surge Data Room", short "Data Room", display
  standalone, theme navy, icons 192/512 and maskable, apple-touch-icon 180), `apple-mobile-web-app-*`
  metas. Standalone mode respects the safe areas. Install hint: iOS Safari only, once per person,
  dismissible, one line in Account ("Add to Home Screen: Share, then Add to Home Screen"); Android
  uses Chrome's own prompt from `beforeinstallprompt`, offered once in Account. Never a banner.
- **Boot frame:** the inline first frame in index.html has a phone variant (no rail, tab bar
  skeleton) so nothing jumps.
- **Images:** page images requested at the device's real width x dpr; thumbnails lazy.
- **Touch:** `touch-action: manipulation` on controls (no 300 ms delay, no double-tap zoom on
  buttons), `-webkit-tap-highlight-color: transparent` with our own `:active` state.
- **Performance budget on a mid Android phone (4x CPU slowdown in Chromium):** first screen
  interactive under 3 s on Fast 4G, scrolling a 200-row list at 60 fps (virtualise lists over 150
  rows if needed).

## 15. Testing

- iPhone: Playwright **WebKit** (Safari's engine) with the `iPhone 15 Pro` and `iPhone SE`
  descriptors (393 x 852 and 375 x 667), and the real iOS Simulator once Xcode is installed.
- Android: Playwright Chromium with `Pixel 7` (412 x 915) and a 360 px small phone.
- Each section: screenshots of every state (list, pushed page, open sheet, empty, loading, error)
  for a staff account and a buyer account, light and dark, into `demo/phone/`. Desktop screenshots
  of the same pages before and after must be identical in layout.
- Unit tests for usePhone, Sheet history behaviour and the long-press / back handling where
  testable; the backend suite must stay green.

## 16. Components and hooks (the shared phone shell, 14 Nov 2026)

Everything here lives in `frontend/src/ui.tsx` unless named otherwise, behind the one breakpoint.
Section code builds phone screens from these pieces only; nothing below draws on desktop unless a
phone screen asks for it, and `Modal`, `MenuButton` and `ContextMenu` switch by themselves.

**Frame and routing**

- **`usePhone()` / `isPhone()` / `PHONE_QUERY`**: true at 760 px and narrower, the same query as
  the CSS. Use the hook in components, `isPhone()` in event handlers.
  `const phone = usePhone(); if (phone) return <PhoneThing />;`
- **`PhoneApp`** (Phone.tsx): the app on a phone, drawn by `App.tsx` in place of the rail and tab
  strip. App tab bar, Rooms/Home, Questions, Trace, Settings list and pages, Account, and the open
  document as a pushed page. Rooms draw their own frame (Room.tsx: room tab bar, More, ⋯).
- **`go(path)`** (App.tsx) pushes a route; **`replaceRoute(path)`** swaps it without a history
  entry (tab bar switches); **`goBack(fallback)`** pops in-app history or replaces with the parent.
  `onPress: () => replaceRoute(\`room/${id}/files\`)`
- **`seedHistory()`** (called once in main.tsx): a phone opening a deep link gets Rooms (and the
  room's section) under it in history, so the first back never leaves the app.

**History-based back**

- **`useBackLayer(open, close, enabled?)`**, also exported as **`useSheetHistory`** and
  **`usePushed`**: while `open`, back (iOS swipe, Android back, the browser button) calls `close`
  instead of leaving the page. Return `false` from `close` to stay open (unsaved input). When your
  own button closes it, call the returned `pop()` first. Sheet, Alert and PushPage already use it.
  `const pop = useSheetHistory(open, () => setOpen(false));`
  `<button onClick={() => { pop(); setOpen(false); }}>Done</button>`
- **`whenSettled(fn)`**: runs `fn` after a back step the app started has landed (go() already
  does this, so a push right after closing a sheet never races the pop).

**Screens**

- **`Screen`** `{ title, large?, sub?, back?, actions?, grouped?, below?, fill?, className? }`: a
  phone page and its one vertical scroll. Nav bar (translucent with a hairline once scrolled), a
  large title that hands over to the nav bar title, `below` for a search field or a segmented
  control, `grouped` for inset lists on grey, `fill` for content that fills the height itself.
  `<Screen title="Rooms" large actions={<NavButton icon="plus" label="New room" onClick={add} />}>…</Screen>`
- **`NavBar`** `{ title, back, actions, scrolled, showTitle }`, **`BackButton`** `{ label, to?, onBack?, exact? }`
  (‹ and the parent's name, never "Back": the title of the page you came from when there is one,
  else `label`; `exact` always shows `label`, as leaving a room says "Rooms" or "Home"), **`NavButton`** `{ icon | text, label, onClick }` (44 x 44),
  **`LargeTitle`** `{ children, sub? }`. Screen composes these; use them alone only in a custom frame.
- **`PushPage`** `{ onBack, title, back: { label }, actions?, fill?, large?, sub? }`: a full-screen
  page over everything, tab bar included (the viewer, a thread, a request, "Show all"). Has its own
  history entry; slides in from the right.
  `{open && <PushPage title="Starred" back={{ label: "Rooms" }} onBack={() => setOpen(false)}>…</PushPage>}`
- **`TabBar`** `{ items: TabItem[] }`, `TabItem = { key, label, icon, badge?, on?, onPress }`:
  icon 24, label 11/500, badge a navy count (`true` for a dot). Tapping the current tab scrolls to
  the top. Badges are never red; overdue counts belong in the screen, not the tab.
  `<TabBar items={[{ key: "files", label: "Files", icon: "folder", on, onPress }]} />`

**Sheets, menus, alerts**

- **`Sheet`** `{ onClose, title?, cancel?, left?, primary?, right?, detents?, initial?, fit?, dirty?,
  footer?, head? }`: bottom sheet with grabber, detents `medium`/`large`, drag and velocity swipe
  (down from large rests at medium, down from medium dismisses), backdrop 40 percent, history
  entry, Escape. Typing in it counts as unsaved input unless `dirty` says otherwise: swipe, back
  and Cancel then ask "Discard changes?". A focused field takes it to large; it follows
  `visualViewport` so the keyboard never covers it. Opening moves focus to the panel (not to a
  button) unless a field inside took it. Inside, `useSheet().dismiss(then?)` closes it.
  `<Sheet title="Filter" detents={["medium", "large"]} right={<SheetButton primary>Done</SheetButton>} onClose={close}>…</Sheet>`
- **`SheetButton`** `{ primary?, danger?, disabled?, onClick? }`: a title-row button that closes the
  sheet after `onClick` unless it returns `false`.
- **`Modal`** (existing): on a phone a title ending in "?" (or `alert`) becomes an Alert with the
  footer's buttons; anything else becomes a large Sheet, the footer's dark or danger button (or
  "Done") moved to the title row, Cancel/Not now/Close dropped (the sheet has its own).
  No change needed in callers.
- **`DialogFrame`** `{ label, header, footer?, onClose, className? }`: for dialogs that draw their
  own header (Share): the desktop card, or a large Sheet on a phone.
- **`ActionSheet`** `{ items: MenuItem[], title?, onClose }`: a menu as an iOS action sheet: rows 52
  px, icon and label, red rows last, Cancel on its own. **`MenuButton`** (new prop `sheetTitle`) and
  **`ContextMenu`** become one on a phone by themselves, so every ⋯ already works.
  `<MenuButton className="nb" label="Room actions" sheetTitle={name} items={items}><I n="more" /></MenuButton>`
- **`Alert`** `{ title, message?, actions?: AlertAction[] | buttons?, onClose }`: centred confirm,
  two buttons side by side (three or more stack), destructive red; back is Cancel.
  **`confirmBox({ title, ok, danger })`** returns a promise:
  `if (await confirmBox({ title: "Delete 3 files?", ok: "Delete", danger: true })) remove();`
- **Toasts** (existing `useToast`): on a phone above the tab bar, full width less 16 px, swipe
  sideways to dismiss.

**Lists and controls**

- **`ListGroup`** `{ head?, foot?, children }` and **`ListRow`** `{ icon? | lead?, title, sub?, value?,
  chevron?, check?, badge?, danger?, disabled?, onClick? }`: inset grouped rows (52 px, 60 with a
  second line), the iOS Settings pattern. Use on a `grouped` Screen or in a Sheet.
  `<ListGroup head="Surge"><ListRow icon="users" title="Surge team" chevron onClick={open} /></ListGroup>`
- **`Disclosure`** `{ id, title, summary?, defaultOpen? }`: heading, one-line summary, chevron;
  open state remembered per `id` in this browser. Give each screen its own ids.
  `<Disclosure id="room:access" title="Access" summary="4 firms, 2 with Edit">…</Disclosure>`
- **`MoreOptions`** `{ id, summary? }`: advanced fields of a settings page under a closed "More
  options" on a phone; on desktop the children render as they are (same DOM).
- **`FilterButton`** `{ count, onClick, label? }` ("Filter", "Filter · 2") with **`FilterSheet`**
  `{ groups: FilterGroup[], value, onChange, onClose, title? }` and **`filterCount(value)`**: one
  filter button per list; choices apply as they are tapped, Reset on the left.
  `<FilterButton count={filterCount(f)} onClick={() => setOpen(true)} />`
- **`PickerRow`** `{ label, value, options, onPick, sheetTitle?, icon?, sub? }`: a row showing the
  current value that opens an action sheet of choices (more than three); a menu on desktop.
- **`Segmented`** `{ value, options: [value, label, count?][], onPick, label, scroll? }`: two to
  five choices with a sliding thumb; `scroll` for a longer row.
  `<Segmented label="Show" value={show} onPick={setShow} options={[["open", "Open", 3], ["done", "Answered"]]} />`

**Sign-in** (SignIn.tsx): **`CodeField`** `{ value, onChange, onComplete }` (six boxes over one
`one-time-code` field on a phone, paste keeps digits, submits at six, WebOTP where offered; the
plain field on desktop) and **`Resend`** `{ sent, onResend }` (unlocks after 30 s). LinkPage uses both.

**Engineering**: `lazy.ts` holds every lazily loaded page (Room, Viewer, Editor, Compare, Trace,
Settings, TimeZoneSelect, SettingsSection) and `prefetchRooms()`; `fileicons.tsx` and `links.ts`
hold the small helpers that used to pull Share, Editor and Compare into the first load.
`public/sw.js` is the service worker (kill switch in its header and docs/DECISIONS.md).
