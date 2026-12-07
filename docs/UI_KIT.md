# UI kit: page bar, menus, phone sheets, keys

Step 1 of the UI clean-up (approved 16 Nov 2026). The authority is `design/UI_CLEANUP_SPEC.md` in the
`ui-cleanup` branch (sections 2.1 to 2.6), its prototype `design/prototypes/app-cleanup.html` and Figma page
`229:5630` (Components `229:5631`). This file is how a screen package uses the kit.

- Code: the block headed `UI KIT` at the end of `frontend/src/ui.tsx`. Styles: the block headed `UI KIT` at the
  end of `frontend/src/styles.css`. Both are new; nothing that live screens use was changed.
- Demo: `#/uikit` in a development build only (`main.tsx` drops it from the production build). Run
  `NODE_ENV=development npx vite build --mode development --outDir <dir>` and serve `<dir>`, or `npx vite`.
- Browser check: `scripts/check_uikit.py <base url> <out dir> [prototype html]` (Playwright, Chromium, desktop,
  iPhone 14 and Pixel 7 profiles). Screenshots and comparisons with the prototype: `design/shots/`.

## Rules the kit enforces for you

- One page bar per page, 56 high, 24 px gutters. Order on the right: toggles, the menu, at most two secondary
  buttons, one primary at the far right.
- The menu exists only with two or more items. One item alone is drawn as an outline button in its place.
- Menu groups are always in this order, with a divider between them: `act` (act on what is shown), `view` (see it
  differently), `out` (take it elsewhere), `room` (the room), then danger last in red.
- Buttons are drawn at 32 px with a 44 px hit area. Counts are plain 12/500 numbers, never pills.
- Labels fold when the bar is narrow (measured on the bar, not the window): the menu label to ⋯ under 1100,
  `fold` secondary buttons to their icon under 1240, a `fold` primary under 1000.
- On a phone (760 px and narrower) the same props give the nav-bar actions: the primary as an icon, then ⋯
  (⋮ on Android) opening a sheet with the secondary buttons first and the menu after, same groups, no shortcuts.
  iOS gets an action sheet with Cancel on its own; Android gets a bottom sheet with 56 px rows.
- Keys never fire while focus is in a field, behind a dialog, or when the bar is not on screen (a pane in a
  hidden document tab).

## An action

```ts
type Act = {
  label: string; icon?: string;
  group?: "act" | "view" | "out" | "room" | "danger";   // default "act"
  keys?: string;             // "⇧R", "N", "F2", "⌘A" (Ctrl+A off a Mac), "⌫". Shown on the right and bound.
  run?: () => void;
  items?: Act[];             // a submenu (View as ▸)
  danger?: boolean;          // forced last, red. Confirm inside run (confirmBox).
  off?: boolean | string;    // blocked by state; a string is the reason under the label ("Not empty")
  hidden?: boolean;          // the role lacks the permission: not drawn, key not bound
  check?: boolean; radio?: boolean; keepOpen?: boolean; warm?: () => void;
};
```

Use `hidden` for permissions (`hidden: !may(perms, "files.delete")`) and `off` for state. Never show an item
the role cannot use.

## A page bar

```tsx
<ActionBar
  scope={<Breadcrumb ... />}                       // or title="Rooms" for a page outside a room
  toggles={<>
    <ViewSwitch label="View" value={view} onPick={setView} options={[["list", "List", "list"], ["grid", "Grid", "grid"]]} />
    <Toggle icon="info" label="Details" on={details} onClick={() => setDetails(d => !d)} />
  </>}
  menu={[
    { label: "Rename folder", icon: "edit", keys: "F2", run: rename },
    { label: "View as", icon: "eye", group: "view", keys: "⇧V", items: groups.map(g => ({ label: g.name, icon: "building", run: () => viewAs(g) })) },
    { label: "Copy link to this folder", icon: "link", group: "out", run: copyLink },
    ...roomGroup,                                   // Invite people, Room settings, Trace a leaked copy, group "room"
    { label: "Delete folder", icon: "trash", danger: true, off: empty ? false : "Not empty", run: del },
  ]}
  secondary={[{ label: "Share", icon: "userplus", keys: "⇧S", run: share }]}
  primary={{ label: "New", icon: "plus", keys: "N", items: [
    { label: "Upload files", icon: "upload", keys: "U", run: upload }, ...] }}
  sheetTitle={folder.name}                          // the line over the phone sheet
/>
```

- `menuLabel="Tools"` in documents. `keys={false}` for a second bar on the same screen that must not bind keys.
- `BarButton` is `{ label, icon?, run?, items?, keys?, title?, disabled?, fold?, count?, id? }`. The primary's
  `keys` (N, I, U) is its single key and appears in its tooltip.
- In a document, give Edit and Download `fold: true` and Share `fold: true` (spec 3.10).
- Do not put an ActionBar inside the viewer's `.vbar`: an old container query there hides every `.lb` label.

## The selection bar

```tsx
{checked.size > 0
  ? <SelectionBar count={checked.size} noun="file" onClear={clear}
      menu={[...move, notify, publish, unpublish, { label: "Delete", icon: "trash", danger: true, run: del }]}
      secondary={[{ label: "Share", icon: "userplus", run: share }]}
      primary={{ label: "Download", icon: "download", run: download }} />
  : <ActionBar ... />}
```

Esc clears the selection, after any open menu and panel.

## A row menu and right-click

```tsx
function FileRow({ f }) {
  const rm = useRowMenu([
    { label: "Open", icon: "pdf", keys: "↵", run: open },
    { label: "Rename", icon: "edit", keys: "F2", group: "view", run: rename },
    { label: "Delete", icon: "trash", keys: "⌫", danger: true, run: del },
  ], { label: f.name });
  return <tr tabIndex={0} {...rm.rowProps}>... <td>{f.name}{rm.button}</td></tr>;
}
```

- `rm.button` is the ⋯ (⋮ on Android), shown on hover and focus of a `tr`, `li`, `[role=row]` or `.arow`.
- `rm.rowProps` gives right-click, the context-menu key and Shift+F10 (menu at the row), and runs an item's own
  key (F2, ⌫) while the row has focus. Focus goes back to the row or the ⋯ when the menu closes.
- On a phone the ⋯ opens the sheet, titled with the row's name.

## A menu anywhere else

`MenuBtn` is a button with a menu (`kind` "ghost", "sec" or "pri"); its ref has `open()`. For full control,
`useMenu(rows, { label })` returns `{ trigger, node, open, openAt, close, isOpen }`: spread `trigger` on your
button and render `node`. `menuRows(acts)` sorts actions into groups with dividers; rows can also be
`{ head: "Status" }` and `"-"` when you lay them out yourself (the Filter menu does).

Keyboard inside every menu: ↓ ↑ Home End move (disabled items are reachable and read with their reason but do
not run), Enter or Space runs, → opens a submenu and ← closes it, a letter jumps to the next item starting with
it, an item's own key runs it, Esc closes one level and gives focus back, Tab closes. Roles: `menu`,
`menuitem`, `menuitemcheckbox`, `menuitemradio`, `separator`; the trigger has `aria-haspopup` and
`aria-expanded`.

## A phone sheet on its own

`<PhoneMenu rows={menuRows(acts)} title="Quality of earnings summary.pdf" onClose={...} />` draws the iOS action
sheet or the Android bottom sheet. A submenu replaces the rows in the same sheet. The older `ActionSheet`,
`MenuButton` and `ContextMenu` are unchanged and still draw iOS sheets everywhere; move screens to the kit as
they switch over.

## View tabs, search and Filter

```tsx
<ViewTabs value={tab} onChange={setTab} label="Requests"
  tabs={[{ key: "open", label: "Open", count: 17 }, { key: "overdue", label: "Overdue", count: 2, urgent: true }, ...]}
  right={<>
    <PageSearch value={q} onChange={setQ} placeholder="Find a request" />
    <FilterMenu value={filters} onChange={setFilters} groups={[
      { key: "status", label: "Status", multi: true, options: [["open", "Open"], ["progress", "In progress"]] },
      { key: "owner", label: "Owner", any: "Anyone", options: [["me", "Mine"], ["none", "No owner"]] }]} />
  </>} />
```

- At most five tabs. `urgent` makes the count red (overdue only). ← → Home End move between tabs.
- On a phone, three tabs or fewer become a segmented control and more become a picker row.
- `FilterMenu` stays open while ticking, shows its count when on, and adds a "Clear" link. On a phone it opens
  the existing `FilterSheet`. Segmented controls are for view modes only, never filters.
- The new tabs use `className="vtabs v2"`. The old `.vtabs` (Rooms.tsx) is untouched.

## Keys (spec 2.4)

- `ActionBar` binds for you: `.` opens its menu, each item's `keys` runs it with the menu closed (an item with
  a submenu opens straight into it), the primary's key runs the primary.
- `useMenuKeys(items, active, { onDot, openSub })` does the same for anything that is not an ActionBar
  (the viewer's Tools, lifted from package H's handler; letters match by physical key, `e.code`).
- `usePageKeys({ search: focusPageSearch, help: () => setKeys(true), go: { o: ..., f: ..., r: ... } })`: `/`
  focuses the page search, `?` opens the shortcuts sheet, G then a letter goes to a room tab.
- `useEscape(open, close, kind)` puts a layer on the Esc stack. Kinds in the order Esc clears them: `dialog`,
  `panel`, `selection`, `viewas`. Menus close themselves before any of these.
- `ShortcutsSheet` lists a page's keys: `rows={[["Search on this page", "/"], ["Redact · Compare", "⇧R · ⇧C"]]}`.
- `fmtKeys("⇧R")` writes a key for this platform: ⇧R and ⌘A on a Mac, Shift+R and Ctrl+A elsewhere.

## The toast that stays (replaces the "Updated" banner)

```tsx
{newer && <StayToast msg={`Version ${newer} is out`} action={{ label: "Open it", run: openNewer }} onClose={() => setNewer(null)} />}
```

It stays until its action runs or it is dismissed; passing toasts (`useToast`) still come and go.

## Notes for the screen packages

- `phone-room.css` has a dead `.pbar` rule (a 3 px progress bar, used nowhere); the kit overrides it with
  `div.pbar`. Remove that rule when the room screens switch over.
- The old `.sec` and `.fold` classes exist in styles.css, so the kit's button modifiers are prefixed:
  `abtn ab-pri`, `ab-sec`, `ab-ghost`, `ab-ic`, `ab-tg`, `ab-fold`. Use the components rather than the classes.
- The prototype's selection bar has no fill; the Figma component has a `--sel` fill. The kit follows the
  prototype. Add `.pbar.selm{background:var(--sel)}` if Ram prefers the Figma look.
