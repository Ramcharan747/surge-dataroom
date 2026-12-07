# Developer tools, stripped page parts, and single-image delivery

Research note, 12 Nov 2026. Read-only: no code was changed. Each claim is tagged **[source]** with a link, or **[judgement]** when it is my own reasoning or memory that I did not re-check today.

## Short answer

We cannot reliably stop, block or detect developer tools. Every detection trick has public bypasses. Each one either misses undocked tools or misfires on normal users (side panels, zoom). And no developer tools are needed anyway: the same page bytes can be taken with a proxy, a HAR export, an extension, or curl with the session cookie. No commercial web data room documents a browser-side block that holds. The ones that claim "screenshot protection" describe blurring and key-blocking, and say themselves that it is a deterrent. What we can do is make the stripping pointless: send each page as one image that already carries every mark (section 4). Then whatever someone saves is traceable. Server-side signals are worth logging and showing to staff. Only a hard page-rate cap is safe to enforce automatically.

## 1. What we have today (verified in our code)

- `backend/dataroom/copies.py` `serve_parts`: lossy WebP q90 (TrustMark plus visible line), then a lossless dot layer, in one "VDP1" body. The lossy part is stored per visit under `served/<visit>/`.
- `frontend/src/api.ts` `fetchPage`: splits the body, decodes both parts and adds the blue dot deltas on a canvas. This request does not send the `x-requested-with` header that other API calls send.
- `backend/dataroom/api.py`: `open_file` logs the IP and User-Agent once per visit. `page()` has no rate limit. `seen` is a 10-second heartbeat from `Viewer.tsx`, sent only while the tab is visible and the page has loaded.
- `Viewer.tsx`: right-click is disabled on the canvas. Pages are prefetched within 1,200 px of the viewport.

## 2. Techniques compared

| Technique | What it stops | Reliability | False positives | Cost | Recommendation |
|---|---|---|---|---|---|
| Window-size difference (devtools-detect) | Nothing; only notices docked tools | Low. Misses undocked tools, says its own README **[source](https://github.com/sindresorhus/devtools-detect)** | High. The README says toggling any sidebar triggers it | Trivial | Do not build |
| `debugger` timing, console getter, `Error.stack` trap, console-flood timing | Slows casual users | Low. Chromium fixed the stack-getter case in V8 in April 2024; patched Firefox builds and prefs defeat the rest **[source](https://blog.pixelmelt.dev/defeating-devtools-detection)** | Medium. Extensions that wrap `console` trip the timing checks (same source) | Can freeze the tab for honest users | Do not build |
| disable-devtool (blocks F12, right-click, debugger loops) | Keyboard shortcuts | Low. The maintainer accepts it is bypassed by disabling JS, packet capture or injected scripts **[source](https://github.com/theajack/disable-devtool)** | Medium | Harms accessibility and the browser | Do not build |
| Blur on focus loss, key blocking (Peony, Digify, Papermark) | Casual Print Screen | Partial. The vendors say mobile, cameras and system capture are not fully covered **[source](https://www.peony.ink/docs/features/security/screenshot-protection)**, **[source](https://digify.com/screenshot-protection.html)** | High. Blurs on every alt-tab | UX cost | Do not build. At most, blur when the tab is hidden |
| Tile shuffle with a per-visit key | Cutting the raw bytes | Low. The key and the unshuffle code ship to the client **[judgement]** | None | Seams hurt lossy compression | Do not build. Single image (section 4) solves the same problem |
| Complementary shares (noise + page minus noise) | Using one part alone | Medium | None | The noise share must be lossless, so the download grows to near the lossless size anyway **[judgement]** | Do not build |
| WebAssembly decoder | Reading our JS | Very low. The output still lands on a canvas any extension can read **[judgement]** | None | Complexity | Do not build |
| EME/DRM video for pages | Some screenshots on some devices | Low on desktop. Chrome on desktop is Widevine L3 (software) with no capture blocking **[source](https://go.buydrm.com/thedrmblog/managing-widevine-drm-for-preventing-screen-capture-and-recording-on-android-devices)**. The black-screen effect depends on hardware overlays **[source](https://groups.google.com/a/chromium.org/g/graphics-dev/c/R14cLG4dRrY)**. EME has no standard way to ask for capture protection **[source](https://lists.w3.org/Archives/Public/public-html-media/2024Dec/0000.html)** | Black screens on some GPUs | Paid DRM licence server and a Widevine agreement; lossy video kills the dot code; a photo still works | Do not build |
| Edge screenshot prevention | Screenshots in Edge | Only for Microsoft Purview-labelled PDFs in OneDrive and SharePoint. Not open to other sites **[source](https://www.digitaltrends.com/computing/microsoft-wants-to-stop-screenshot-leaks-one-edge-tab-at-a-time/)** | n/a | n/a | Not available to us |
| OffscreenCanvas in a worker | Nothing; the final bitmap is still on screen and readable **[judgement]** | n/a | n/a | n/a | Do not build |
| One image carrying every mark | The stripping attack itself | High | None | 3x download if lossless (section 4) | **Build** |
| Server signals (section 3) | Bulk scraping | Medium | Low if only flagged | Small | **Build, flag only**; hard rate cap only |

**Vendors.** Locklizard says browser viewers cannot stop screen recording or screenshots and that real control needs its installed app **[source](https://locklizard.com/document-security-blog/stop-screen-sharing)**. I found no Datasite, Firmex or Ansarada document claiming a browser screenshot block. Intralinks' support site mentions black screens on protected files, but the page returned 403 to me, so I could not check how it works. ShareVault claims screenshot blocking **[source](https://sharevault.com/product/sharevault-vs-competitors/sharevault-vs-legacy-datarooms?id=1)**, mechanism undocumented. Everyone falls back on dynamic watermarks, as we do.

## 3. Server-side signals

| Signal | Use |
|---|---|
| Pages per minute per visit, beyond any scrolling speed | Throttle (slow down, return 429; the viewer retries). A scrollbar drag can fetch many pages legitimately, so never block on this alone **[judgement]** |
| Pages fetched with no `seen` heartbeat for them | Flag. Strong sign of a non-viewer client |
| One visit used from several IPs or User-Agents | Flag. A VPN or mobile network change also causes it |
| Page request missing `Sec-Fetch-Site: same-origin`, `Sec-Fetch-Dest: empty`, or our own header | Flag. Easy to fake, but it catches naive scripts. Add the header in `fetchPage` first **[judgement]** |
| Headless or automation User-Agent | Flag. Trivially spoofed |
| TLS fingerprint (JA4) | Flag only, and only if the reverse proxy computes it. Core JA4 is BSD-3; the rest of JA4+ is under the FoxIO licence, which bars monetised use **[source](https://github.com/FoxIO-LLC/ja4)**. Chrome randomises extension order, which broke JA3 **[judgement, from memory]** |

## 4. One image per page (owner's question)

Once a page is one image with all marks inside it, there is nothing left to strip. The options below use the measurements we already have.

**Load time per page** (TCP/TLS overhead ignored) **[judgement, arithmetic]**:

| Link | Today, 200 KB | Lossless WebP, 640 KB | Lossless PNG, 1,090 KB |
|---|---|---|---|
| 700 KB/s (India to Germany tunnel) | 0.29 s | 0.91 s | 1.6 s |
| 5 Mbit/s (hotel Wi-Fi) | 0.32 s | 1.0 s | 1.7 s |
| 25 Mbit/s | 0.06 s | 0.2 s | 0.35 s |
| 100 Mbit/s (US office) | 0.02 s | 0.05 s | 0.09 s |

On top of this, the server spends about 0.4 s encoding each page on first view, because the visible line carries the visit time. A 100-page full read sends about 64 MB instead of 20 MB.

**Option 1: one lossless WebP (about 640 KB).** Dots stay pixel-exact by definition. All 66 tests and the 77 px crop result carry over unchanged. Higher `-m` / `-z` settings only trade encode time for size. `near_lossless` changes pixel values on purpose **[source](https://developers.google.com/speed/webp/docs/cwebp)**, so it would break the dots. Do not use it. Decoding a 1.9 MP lossless WebP should take tens of milliseconds on a laptop **[judgement; measure]**.

**Option 2: one lossy image with a code that survives compression.** Our dots fail under lossy WebP for a specific reason. VP8 lossy stores colour as 4:2:0 YUV: chroma at half resolution and quantised harder **[source, RFC 6386](https://datatracker.ietf.org/doc/html/rfc6386)**. Blue-channel dots at a 7 px pitch land mostly in subsampled chroma and are lost. A code built for the codec would work differently **[judgement]**:
- small luma changes (about plus or minus 2 levels) in 8 x 8 blocks aligned to the 4 x 4 / 16 x 16 transform grid, or quantisation-index modulation on mid-frequency coefficients;
- read with the clean page as reference, as `mark.read_aligned` already does, scoring correlation against each candidate's pattern.

There is also a free gain. We already store exactly what each visit received (`served/<visit>/`). Each person's copy carries their own TrustMark noise across the whole page, so a pixel-exact crop of a single lossy image can be traced by finding the stored served page it matches. No separate dot code is needed. This will fail where the noise rounds away to identical pixels. That is likely in pure white margins. So measure it, and add the luma code for those areas. A 77 px crop is about 90 blocks of 8 x 8, which is plenty for an informed correlation test on paper. Realistic expectation: 64 to 100 px crops that contain text; white-only crops are unproven. Readability: plus or minus 2 luma levels in 8 x 8 blocks is similar in strength to TrustMark P (mean change 0.68 of 255, our bakeoff). It should not touch text edges. Keep it off pure white if testers see mottling. One risk: browsers must decode the WebP to the same pixels as Pillow. Chrome uses libwebp. Safari uses Apple's decoder, and YUV-to-RGB rounding may differ by 1 level. The "nearest served page" match tolerates that, but exact equality would not.

**Option 3: JPEG XL or AVIF.** JPEG XL is on by default only in Safari 17+. Chrome 145 has it behind a flag. Firefox reports conflict **[source](https://www.theregister.com/2026/01/14/google_rekindles_relationship_with_jilted/)**, **[source](https://www.corewebvitals.io/pagespeed/jpeg-xl-core-web-vitals-support)**. Not usable as the only format. Lossless AVIF decodes in all four browsers, but is usually larger than lossless WebP for noisy images **[judgement]**. Not worth it.

**Option 4: cheaper TrustMark.** `WM_STRENGTH` defaults to 1.0. At 0.8 the mark still survives screenshots and social-media recompression, at reduced robustness **[source](https://github.com/adobe/trustmark/blob/main/python/CONFIG.md)**. Lossless size comes from noise entropy. The residual is already under 1 level on average, so lower strength means more untouched pixels, and that compresses better. Marking only half the 4 x 6 tiles (checkerboard) roughly halves the noisy area, perhaps to about 400 KB lossless **[judgement; measure]**. The cost is that some 200 to 300 px crops would land on unmarked tiles, and our bakeoff shows TrustMark needs at least one whole tile.

**Option 5: progressive loading.** WebP has no progressive mode. A readable low-resolution preview would itself be a strippable image. Use instead a tiny blurred placeholder (about 1/8 scale, a few KB, unreadable), and prefetch two pages ahead instead of 1,200 px. This hides most of the lossless delay **[judgement]**.

**Recommendation.** Ship Option 1 now: it is certain, keeps every tested result, and costs under a second per page even on the worst link we measured. On a US server it costs almost nothing. In parallel, measure Option 2. Switch to one lossy image only if it reads 77 to 100 px crops on our test pages in Chrome, Safari and Firefox screenshots.

**Measure on the server before deciding:**
1. Lossless WebP size and encode time at `-z` 0, 3 and 6, with TrustMark at strength 1.0 and 0.8, and with half the tiles marked.
2. For one lossy q90 image: distinguish 20 people's served pages on 1,000 random 77 x 77 crops, split into text crops and white-only crops.
3. The same with a luma 8 x 8 code at plus or minus 1, 2 and 3. Include blind reading tests of a code listing at 100%.
4. Browser decode against Pillow decode: max pixel difference for Chrome, Safari and Firefox canvas screenshots.
5. Time to first visible page at 5 and 25 Mbit/s with the placeholder and prefetch.

## 5. Legal and ethical limits

- Do not run anti-debugging that loops `debugger`, floods the console or freezes the tab. It harms honest lenders and screen-reader users, and it buys nothing **[judgement]**.
- In the EU, reading device characteristics for fingerprinting falls under ePrivacy Article 5(3) **[source](https://edpb.europa.eu/system/files/2024-10/edpb_guidelines_202302_technical_scope_art_53_eprivacydirective_v2_en_0.pdf)**. Server logs of IP, User-Agent and request timing that we receive anyway do not read anything from the device. GDPR recital 49 names network security as a legitimate interest **[judgement, from memory]**. Avoid canvas, font or WebGL fingerprinting scripts. Say in the "About this view" modal that access is logged with IP and browser.
- Under CCPA, security and integrity is a permitted business purpose. Do not reuse these logs for anything else **[judgement]**.

## 6. Steps for our app

1. `copies.serve_parts`: add `mark.dot_layer` to the visible-line image. Encode one lossless WebP and store it in `served/<visit>/`. Trace against it as now, since the dots are exact.
2. `api.ts` `fetchPage`: drop the VDP1 split. Use one `createImageBitmap` and one `drawImage`. Send the `x-requested-with` header.
3. Worker: pre-encode the next three pages when a visit opens, so the 0.4 s encode is never waited on.
4. `Viewer.tsx`: a tiny blurred placeholder, and prefetch two pages ahead.
5. `api.py` `page()`: per-visit rate throttle returning 429. Log IP, User-Agent and `Sec-Fetch-*` per page fetch. Add a staff "unusual access" flag (no heartbeat, several IPs, rate) in Activity.
6. Run the measurements in section 4. Record the outcome in `docs/DECISIONS.md` and replace the trade-off note at line 64.
