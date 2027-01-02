# CCWerner Design System

Version: 1.4

CCWerner borrows the *interaction language* of iPhone/iOS and the design
engineering standards from [emilkowalski/skills](https://github.com/emilkowalski/skills)
(especially `apple-design`, `emil-design-eng`, `pick-ui-library`, `review-animations`
and `learn-taste`). It does not copy Apple assets or wrap a ready-made iOS UI kit.

The product is a desktop agent. Do not draw a phone frame, notch, or Dynamic
Island. Use desktop layout with iOS material, grouping, typography and motion.

## Direction

- Grouped cards first, local Liquid Glass second.
- Main palette is black / neutral gray. Blue is not an accent color.
- Color is reserved for status: green = verified, amber = warning / trusted code,
  red = failure. Status always has a label and an icon, never color alone.
- Calm, precise, premium. Motion explains change; it is not decoration.
- Light and dark themes follow the system by default.

## Color

| Role | Light | Dark |
| --- | --- | --- |
| Window background | `#F2F2F7` | `#000000` |
| Grouped card | `#FFFFFF` | `#1C1C1E` |
| Secondary fill / selected | `#E5E5EA` | `#2C2C2E` |
| Tertiary fill | `#F2F2F7` | `#3A3A3C` |
| Primary text | `#1C1C1E` | `#F5F5F7` |
| Secondary text | `rgba(60,60,67,.62)` | `rgba(235,235,245,.62)` |
| Tertiary text | `rgba(60,60,67,.40)` | `rgba(235,235,245,.40)` |
| Separator | `rgba(60,60,67,.16)` | `rgba(84,84,88,.55)` |
| Primary action fill | `#1C1C1E` | `#F5F5F7` |
| Primary action text | `#FFFFFF` | `#1C1C1E` |
| Primary action pressed | `#000000` | `#FFFFFF` |
| Glass background | `rgba(255,255,255,.72)` | `rgba(28,28,30,.72)` |
| Glass highlight edge | `rgba(255,255,255,.65)` | `rgba(255,255,255,.14)` |
| Verified | `#34C759` | `#30D158` |
| Warning / trusted code | `#FF9500` | `#FF9F0A` |
| Failure | `#FF3B30` | `#FF453A` |

Raised surfaces use a soft translucent shadow and background separation, not a
heavy border. Lists use hairline separators.

Glass is only used on floating chrome: the composer, a toolbar that overlaps
scrolling content, and sheets. Never stack translucent surfaces. Glass gets no
blue tint and no decorative colored glow.

Focus ring: light theme is a black outer ring with a white gap; dark theme is a
white outer ring with a black gap.

## Typography

System font stack first. On Windows use `Segoe UI Variable` / `Segoe UI` with
`Microsoft YaHei UI` for Chinese. Never ship SF Pro.

| Style | Size / line-height | Weight | Tracking |
| --- | --- | --- | --- |
| Large title | 28 / 34 px (mobile-style page title) | 700 | -0.02em |
| Title | 20 / 25 px | 600 | -0.01em |
| Headline | 15 / 20 px | 600 | 0 |
| Body | 15 / 22 px | 400 | 0 |
| Footnote | 13 / 18 px | 400 | 0.01em |
| Caption | 11 / 13 px | 500 | 0.02em |
| Code | 12.5 / 19 px, monospace | 400 | 0 |

Body copy is capped near 65ch where it is long-form. The current stylesheet uses
`px` sizes matched to the WebView's display scaling; moving all type to `rem` is
still a future accessibility improvement. Tabular numbers for timings and
counters.

## Spacing, radii and icons

- 4px base grid; common spacing: 8, 12, 16, 20, 24, 32.
- Radii: 10 small controls/chips, 14 buttons/inputs, 20 grouped cards, 28 sheets,
  999 capsules.
- Current control heights: 32px compact controls, 38–40px standard inputs/buttons
  and composer controls. Primary action buttons share the 40px standard height.
- Icons: `lucide-react`, 1.75px stroke, rounded joins. No SF Symbols.

## Layout

- Default window 1320x860, minimum 1040x680.
- Inset grouped sidebar, 248-280px wide, collapsible. Groups: 会话, 技能, 插件,
  运行记录, 设置.
- Chat column single-column, max ~780px. User messages are right-aligned blue-free
  dark capsules with light text. Agent output is set directly on the background;
  tool calls and artifacts are grouped cards.
- Composer is a floating neutral glass capsule at the bottom of the chat column.
  Attachments are chips; the send button is a circular primary-action button.
- Approvals, package install/test reports and package detail use bottom sheets.
  Popovers are origin-aware.
- No command palette opening animation. Keyboard-initiated surfaces appear
  instantly.

## Components

### Buttons

- Press feedback starts on pointer-down: `:active { transform: scale(.97) }`,
  `transition: transform 160ms var(--ease-out)`.
- Never use `transition: all`, `ease-in`, or `scale(0)` entrances.
- Hover motion is gated by `@media (hover: hover) and (pointer: fine)`.

### Sidebar

Selected row is a secondary-fill capsule with primary text. No accent bar, no
blue. Sidebar is a heavier opaque material than floating chrome.

### Skills and Plugins pages

The sidebar separates 技能 and 插件; there is no combined "capability pack" or
"bundle" concept. Both pages borrow the AstrBot gallery pattern without its
color system: an underline filter row, search field, status filter, and a
two-column card grid. No stat-card strip.

The Skills page lists local skills and skills supplied by plugins. Local skills
show a source chip, verification pill, enable switch, description, version,
re-test action and a 详情 action; clicking the card or 编辑 opens the file editor.
Plugin-provided skills show a 插件：name source chip, a lock, a disabled-plugin
warning when relevant, and a 查看 action. They have no switch or delete action
and their 详情/management stays on the Plugins page. Verified skills can be
toggled from the card; unverified or failed skills open the detail sheet for
explicit confirmation.

The Skills page primary action is 上传技能. It opens an AstrBot-style batch
uploader: a drag-and-drop/multi-file zip zone, per-file validation status,
duplicate selection skipping, preview of discovered skills, and a batch install
action. Each zip may contain one or more SKILL.md skills.

The Plugins page lists only tool plugins. Each card shows an icon tile, name,
type chip, plugin id, verification pill, top-right enable switch, two-line
description, permission chips, and a footer with version, trust/tool metadata,
re-test and a 详情 action. 详情 opens the existing detail sheet. 安装插件 opens a
bottom sheet with four visible stages: validate → permissions → test → result.
Permission choices follow tool type and risk: built-in tools show only allow once
and deny; non-high-risk plugins may show allow once, allow for session, allow
for this workspace and deny; high-risk plugins hide the session option.

The skill editor is a wide bottom sheet with a collapsible file tree on the
left and a monospace text editor on the right. Local skill files can be saved,
show an unsaved indicator, and support reload; plugin-provided skills are
read-only with an explicit lock banner. The neutral black/white/gray palette,
system fonts, and Lucide icons remain unchanged.

### Chat

Streaming tokens do not animate individually. New messages may use a 200ms
fade/translate of 8px. Tool calls appear as rows with icon, name, status,
duration, structured error code when present, and output details that expand
in place. Do not stagger every streamed list.

v1.3 chat controls keep the same material and spacing rules: the model and
permission selectors are compact secondary-fill pills in the composer bar;
provider cards and the provider editor use grouped cards and bottom sheets;
reasoning is a quiet, collapsed disclosure block above the answer. Full access
uses the warning token and a persistent text warning; it never relies on color
alone.

### Chat deliverables

When an assistant turn creates or changes files, a quiet `交付物` label and a
single vertical group of file cards appear below the answer. Every type uses
the same file card: a 30px rounded icon tile, filename, and right-aligned file
size. Images are not shown as thumbnails and do not get a special card. There
is no second action row or overflow menu.

The whole file card is the only click target. Clicking uses the system default
program to open the file; executable and script files are not gated by an
extra confirmation (the user explicitly chose direct open). Missing files keep
their card, switch the caption to `文件已不存在`, and are disabled. All
deliverables stay expanded — never collapse or truncate the list. Cards use the
normal grouped-card surface (`--bg-card` + card shadow), not glass or blue
accents. The same group appears in a live turn after `deliverables.updated` and
in persisted assistant messages after reload. Existence is checked when the
session is loaded or a deliverable event arrives; a file deleted while its card
is already on screen is reflected after reopening the session (there is no
filesystem watcher).

### Runs

Grouped by date. The detail sheet shows the run status, tool-call count,
persisted tool summaries (name, stable model tool-call id, duration, status,
exit/error code, raw output bytes and spill flag) and permission decisions.
Full raw spilled output stays in its local file and is not embedded in the
sheet or diagnostics export.

## Motion

Use the repository's tokens and rules:

```css
--ease-out: cubic-bezier(0.23, 1, 0.32, 1);
--ease-in-out: cubic-bezier(0.77, 0, 0.175, 1);
--ease-drawer: cubic-bezier(0.32, 0.72, 0, 1);
--duration-press: 160ms;
--duration-popover: 180ms;
--duration-sheet: 380ms;
```

- Enter/exit: `ease-out`; on-screen movement: `ease-in-out`; hover/color: ease.
- Press 100-160ms; tooltips 125-200ms; dropdowns/selects 150-250ms; sheets
  200-500ms.
- Use CSS transitions for simple state feedback and Motion for springs, gestures,
  layout changes and exits. Keyframes are forbidden for rapidly triggered UI.
- Default spring is critically damped (`bounce: 0`, ~0.35-0.4s). Slight bounce is
  only for momentum-driven gesture release.
- A sheet can be dragged by its grabber and dismissed by flick. Track 1:1 from
  the grab offset, carry release velocity, and keep the animation interruptible.
- No animation on keyboard actions or anything invoked 100+ times a day.
- Exit along the same path as entry and slightly faster than entry.
- The user must be able to interact with an element while it is moving.

## Accessibility

- Honor `prefers-reduced-motion: reduce`: replace slides/springs with short
  cross-fades; no overshoot.
- Honor `prefers-reduced-transparency: reduce`: glass becomes opaque and blur is
  removed.
- Honor `prefers-contrast: more`: defined borders, near-solid surfaces.
- Keyboard focus is always visible. Dialogs and sheets use the Base UI primitives
  for focus trap, dismissal and ARIA.
- All status has a text label. Minimum text contrast 4.5:1 for body copy.

## UI stack

- React + TypeScript + Vite in a Tauri 2 shell.
- CSS variables + a tokenised global stylesheet (split into CSS Modules when
  scope demands it).
- Base UI for dialog/drawer/popover/menu/select primitives.
- Base UI Drawer for bottom sheets: focus trap, swipe-to-dismiss and ARIA come
  from the primitive; CCWerner supplies material and motion tokens. Motion is
  available for future gesture-heavy components, not required for simple state
  feedback.
- Sonner for toasts.
- `cmdk` only when the command palette is built.
- zustand only once shared state actually needs it.

## Quality checks

- `DESIGN.md` is required reading before UI changes.
- Visual regression screenshots: chat, permission sheet, skill list, skill
  upload, skill editor, plugin list, install flow, settings, both themes.
- Worst-case data: long skill/plugin names, long permission reasons, empty lists, many
  runs.
- Check reduced motion, mid-animation interruption, exit symmetry and press
  feedback.
