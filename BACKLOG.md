# BACKLOG.md

Living list of queued work. Add to it as ideas arrive; move items out when they ship.
Not ordered by priority — see "Suggested order" at the bottom.

**How to use this:** each item states what it is, why, and what's already decided, so a
prompt can be written from it without re-litigating. Open questions are listed
explicitly — resolve them before building, not during.

---

## Queued

### Month plus campaign to date in one report (queued 2026-12-17, plan only)

**What.** A monthly report that shows the month (or the latest flight) beside the campaign to
date, from a second export set: the month's attribution and delivery exports, and the same
two pulled for the whole campaign. Today a rep builds two reports and the monthly one has no
context. The reference is the hand-built November report from the flighted bank review.

**Inputs.** Two optional uploaders under the existing ones: "Campaign-to-date attribution
export" and "Campaign-to-date delivery export". Nothing to type. The pair is recognized, not
trusted: same advertiser and RFPID(s), a period that contains the month's, and delivered
impressions at least the month's (the wrong-file guard's checks, reused). A to-date set that
fails is ignored with one review line.

**What changes on the slides, and what does not.**

1. Cover: "<Month> flight and campaign to date", both date ranges.
2. At a glance: the month's tiles as now, plus one small table, month beside to date
   (impressions, households reached, households that visited, attributed rate, cost per
   visiting household when the toggle is on).
3. By flight: `report_wrapup.by_flight_facts` on the to-date pair, the month's flight marked.
4. Creative table: month impressions and rate, to-date rate.
5. Where Visitors Went: top pages with a month and a to-date column; sections from the month.
6. Response timing: the month's recency; referral from the to-date pair, labelled.
7. ZIP slides and the ZIP plan: the to-date pair (more volume), the month as a second period
   for the plan's "every period" removal test (`zip_plan.plan(other_periods=...)` already
   takes it).
8. Everything else reads the month.

**Rules already built that this uses.** `with_referral_check(to_date_shares=...)` (a month
bucket at zero that is over 10% to date); `zip_plan.leave_out` applied to both pairs with one
panel; the sequential-audience rule on the to-date pair; unique visitors are never summed
across the two sets (same pixel, the month is inside the to-date figure).

**Rules to settle with Matt before building.**

- Which pair drives the facts the model drafts from: proposed, the month, with a
  `campaign_to_date` block of headline figures and flight rates it may cite as context.
- Cost per visiting household to date needs the to-date cost; proposed, one more number
  input shown only with both the toggle and the to-date pair.
- What a monthly report with a to-date pair is called in history, and whether "Rebuild"
  needs both pairs stored (proposed: store both parsed objects in `report_json`).

**Build order.** (1) `report_assembly.with_campaign_to_date(attribution, delivery, to_date)`
stamping a validated pair, and the pairing checks, pure and tested; (2) facts block and the
at-a-glance table; (3) by-flight, creative and page columns; (4) ZIP slides from the to-date
pair; (5) the page's two uploaders, review lines and history. Each step leaves a report with
no to-date pair byte-identical. Template: the at-a-glance table needs a named table shape,
so a v0_20 (a handoff to Matt: one table shape "ToDateTable", 3 columns, under the tiles).

### Page stages phase 2: stages replace the goal path (queued 2026-11-24; superseded 2026-12-17 for non-dealer reports, see DECISIONS.md)

Phase 1 (shipped 2026-11-24) puts stages on the key-pages slide, the top-10 slide, the highlights/takeaways and the one-sheet; the goal path (its bars on the Analyst / "Compare locations" URL slide, the St. James confirmation rules, the rep's "Page grouping" panel) is untouched. Phase 2: the goal path is drawn from the stages, the confirmation step becomes the Act stage's confirmation pages, and "Page grouping" folds into "Page groups". Decide then whether contact/party/kids' pages (excluded from the goal path by the St. James rule, Act in the stages) count toward the goal.

### Multi-file attribution: one export per RFPID (queued 2026-11-04)

No item for this existed before; this is it. Per-audience pages, markets and ZIPs need one attribution export per RFPID -- the dashboard's single export sums every RFPID, so the audience comparison (template v0_18) can show each audience's totals, creatives and retargeting line but not its own pages, markets or ZIPs, and market judgments can't use the audience mix unless a linked proposal supplies it. Shape when built: one upload slot taking several exports, each matched to an audience by its RFPID; the combined report still built from their sum; the audience slide gains per-audience pages and top ZIPs, and `market_audience_basis` reads the real per-audience market split instead of the proposal's targeting. Open: whether the per-RFPID exports always sum exactly to the combined one (check on the first real pair).

### Multi-audience review follow-ups (queued 2026-11-04)

- **Audience names aren't editable.** The export truncates segment names ("DEMO Career Business Owners Executives Small"); the rep's own deck renamed them ("Commercial -- SMB Owners & Execs"). An "Audience names" editor beside "Creative names", carried like the landing pages.
- **The recap's report period can run past the export date** (delivery flight booked to Nov 22, data through Oct 31, export Nov 4). Decide whether the period stops at the last data week.

### Live Sports attribution follow-ups (queued 2026-11-03)

Built (commit on dev, template v0_17 uploaded inactive as report version 16). Left for later, each small:
- **The rep's own page and creative names don't reach the sports slides yet.** "Page grouping" and "Creative names" edit the standard file's pages and creatives; the sports slides use the default names (a page reads "Drivetosave", a creative keeps the client's abbreviation). Pass `page_overrides`/`creative_names` through to `sports_attribution_facts` and offer the sports creatives in the same editor.
- **Series and prior-period logic don't know about sports-only reports.** A sports-only report logs the sports file as `"attribution"` (with `"sports_only": true`); `evidence_periods`/`resolve_open_series` would read it as an ordinary period of that advertiser's series. Decide whether sports-only reports form their own series.
- **"Rebuild" and the one-slide summary/case study** read the standard figures; neither has a sports variant.
- **Default highlight bullets** (used only when nothing is drafted) describe the standard campaign alone in a both-files report.


### AppTest re-parses app.py on every rerun -- most of what the local half now spends (queued 2026-11-03)

Found measuring the Build-page speedups: `streamlit.testing.v1.AppTest` builds a new `ScriptCache` inside every `run()`, so each test rerun runs Streamlit's magic rewrite over the 23,600-line `app.py` again (2.4-4.5s measured, plus 0.1-0.2s to compile), and a fresh `MemoryCacheStorageManager`, so the app's `st.cache_data` loaders (rate card, market profiles) refetch on every test rerun. The real app does neither. After the app-side fixes, a Build-page rerun's own script time is ~1.3s, but a test rerun still costs ~5s; this is most of the difference, and it applies to nearly every AppTest suite, not just the slow ones. A shared test helper that keeps one compiled script per path for the process (and one cache store per AppTest) would likely halve the whole sweep. Open: it patches Streamlit internals, so pin it to the installed version and fail loudly when the private names move, and decide where it hooks in (each test file imports AppTest itself; CI already uses `tests/ci/sitecustomize.py`).

### SHIPPED 2026-11-03 -- The local half: app speedups, two files split, balanced chunks (queued 2026-11-03)

Matt chose (d), app speedups then split. Built:
- **App speedups, behavior identical:** the Audience finder's near-duplicate fold is cached on the exact segment list (`segment_recommend.collapse_in_order`, with its two pure helpers memoized): same clusters, 3.5s to ~1s first call, instant after. `report_assembly.zip_place_name` walks places outward from the zip's latitude and stops once latitude alone is farther than the best so far: same place and distance as the full scan on 400 random and 60 extreme zips, ~50x faster. Case studies, vault slides and the team list are read through a 120s cache in `db.py` that every write clears. A Build-page rerun's script time went from ~5.3s to ~1.3s; measured end to end through AppTest, a repeat rerun went from a median 8.3s to 5.3s (same machine, same minute). Guard: `tests/test_rerun_caches.py`.
- **Split:** `test_group_geo_resolution.py` (397s) into itself (225s, now passes in CI) and `test_group_geo_autofill.py` (150s, local: a Wide Orbit schedule); `test_attribution_reports_page.py` (552s) into itself (353s) and `_2` (300s). All 91 and 223 checks are still there, compared label by label.
- **Chunks:** the local half runs as six foreground calls, `--local-only --chunk i/6`, filled longest-first from measured runtimes (`run_all.LOCAL_SECONDS`): 6.2-7.2 min each. Chunk 1 runs the drift check.
- **Result, measured one file at a time on 2026-11-03 (a loaded machine, ~2 GiB free):** 41 local-only files, all PASS, 39.7 min, peak 1.32 GiB (Tier 1). The total moved little because of the AppTest re-parse above.

### `test_flight_mirror.py` offline KeyError: check without the stand-ins (queued 2026-10-29, narrowed 2026-11-03)

Found while building the CI split: with Supabase unreachable it raised a session_state KeyError (`flight_start_e_1`) when editing a per-month row in the custom-flighting mirror. It now passes in the CI simulation and is in CI, but that simulation includes the market-profile stand-in, so it isn't yet known whether the offline path was fixed or the stand-in hides it. Run it in the simulation with the stand-ins off (`CI_SIM_NO_STAND_INS=1`); if it fails, the form misbehaves offline, which CLAUDE.md forbids. (`test_avails_seeding.py`'s half of this item was the test: offline, a market with no profile image is offered as "Denver  (no profile slide)", and the test picked the bare "Denver", which matched no option. The test now picks what the picker shows.)

### SHIPPED 2026-11-03 -- CI stubs that would move files out of the local half (queued 2026-10-29)

Built: `tests/ci/deck_skeleton.py` (skeletons of the active master and report template, drift-checked by `run_all.py --local-only`), `tests/ci/stand_ins.py` (catalog and market profiles from committed data). 20 files moved to CI; local-only went from 60 to 40. → DECISIONS.md "The sweep split".

### SHIPPED 2026-10-29 -- Run the test sweep in GitHub Actions on push to dev (queued 2026-10-22)

Built: `.github/workflows/ci.yml`, `run_all.py --ci/--local-only` (`LOCAL_ONLY`), `tests/ci/sitecustomize.py`, `ci_status.py`; the nightly merge's step 1 uses them. → DECISIONS.md "The sweep split". Original item:

Run the test sweep in GitHub Actions on push to dev (Linux runner). Mark tests needing PowerPoint/COM or live API keys and skip them in CI; keep those for the local pre-merge check. Goal: the nightly merge checks a green CI run instead of running the full sweep locally.

**First after the 2026-10-29 merge, ahead of the avails-split bug** (Matt, 2026-10-29): a chunk stopped for low memory has now held up four nightly merges.

Why now: the local chunked sweep (~20 min, 115 files) has been stopped mid-run for low memory **5 times** (2026-10-21 to 10-23) -- on 2026-10-23 with no test, app-server or headless-browser process left running, the rest of the machine (Chrome, Teams, Outlook) leaving ~3 GB free of 16 GB. Working around it means running each chunk's files in short foreground batches by hand. And one file (`test_attribution_reports_page.py`) needs its own 1500s ceiling under load.

Rough estimate of what CI would have to skip or supply, from a grep on 2026-10-22 (`tests/test_*.py`; an over-count, since many files already skip only the affected part):
- **PowerPoint / COM -- ~13 files touch it** (`test_draft_regression`, `test_report_assembly`, `test_group_scenarios`, `test_targeting_map`, `test_case_study_import`, `test_avails_table_sizing`, `test_font_resolution`, ...). Most already SKIP just their COM checks when `win32com` is absent (CLAUDE.md: "every caller skips when it's absent"), so they can run in CI as-is with those checks SKIPping. Only a whole-file COM dependency needs a marker.
- **Live API -- 3 files**: `test_draft_live` (already excluded from the sweep), `test_attribution_draft_live`, `test_categorize_live`. Skip in CI; keep as the local Tier 2.
- **Gitignored real client fixtures -- ~35 files reference them** (the Hershey/Annapolis/Wilmington avails PDFs, Wide Orbit schedules, attribution exports, the master deck). They SKIP without the files today, so CI would silently lose that coverage. Decide: keep these for the local pre-merge check, or supply the fixtures to CI as an encrypted artifact/secret.
- **Network -- 3 files** (`test_geo_resolver`, `test_group_geo_resolution`, `test_group_scenarios`: the free Census geocoder). Allowed on a GitHub runner, but slow and occasionally flaky; consider a recorded-response cache.
- **Supabase -- ~9 files read real data** without a stub (`test_cross_module_refs`, `test_slide_vault`, `test_wideorbit`, ...). Needs a read-only service key as a repo secret, or stubs. No CI run may write to production.
- Windows-isms to check: `%TEMP%` paths, PowerShell helpers, `tasklist`. Python itself is portable.

Shape: a `ci` marker (or an allow-list in `run_all.py`) for "safe on Linux with no secrets"; the nightly merge's step 1 then reads the latest dev CI result and only runs the local COM/live/fixture set itself.

### After the QA-031 merge -- a deterministic notes check for a total vs. a monthly budget (queued 2026-10-28)

The model sets `total_budget_period`; nothing in Python checks it against the notes. Add a pure notes check (like `detect_gdw`) returning "month", "campaign" or ambiguous, compared with the model's period: agreement shows nothing; disagreement or ambiguous wording is a rep-facing card ("Is $20,000 the total or per month?"), and the draft stays as drafted until it's answered -- never a silent guess. Test wordings (Matt, 2026-10-28):
- Monthly: "$10K/mo", "10k per month", "$10,000 monthly", "monthly budget of $10,000", "$10,000/month for 3 months", plus QA-022's "$10,000 a month for 2 months" and QA-031's "at $10,000 a month".
- Total: "$20K total", "$20,000 for the campaign", "$20,000 budget", "budget is 20k", plus Roofing's bare "$20,000." and "$15,000 over 3 months" (Sunrise, Tier 2).
- Ambiguous: a bare amount ("$20K", "budget is 20k") in notes that also mention months without tying them to it.
Not built now: in QA-031's live runs the model read the period right every time; the defects were the lines (DECISIONS.md, "A per-month budget's lines").

### After the 2026-10-29 merge -- a flaky failure in `test_draft_followups.py` (queued 2026-10-29)

In the 2026-10-29 pre-merge sweep on `d7a0d69`, `test_draft_followups.py` failed inside `run_all.py --chunk 3/8` after 7.9s (it normally takes ~70s, so it stopped early), then passed twice: once alone, once in a rerun of the same chunk. The failing run's output wasn't kept (the shell showed only the last lines). Investigate before it's waved through again: rerun chunk 3 with its log kept until it reproduces, capture the traceback, and find the cause (something another process held, a stale background run, or real order or timing dependence). A flaky test is how real failures start getting waved through (Matt, 2026-10-29).

### Screenshot and walk scripts shut down what they start (2026-10-23)

Every script that starts a local app server or a browser -- the Playwright card/screenshot walks, `build_user_guide.py`, any `streamlit run` a walkthrough launches -- stops both when it finishes or fails (`try/finally`: `browser.close()`, then terminate the server process and wait for it). A leftover headless Chromium or Streamlit server holds memory for the rest of the session, which is exactly what the local sweep keeps running short of. A quick check after a walk: no `python`/`streamlit`/headless-Chromium process the script started is still listed.

### On hold — attributed rate per bought geography on Delivery Breakdown (St. James round 2, 2026-10-09)

The ask: Delivery by Geography gains an "Attributed rate" column (Geography | Delivered | Attributed rate), each geo's rate summed from ATTRIBUTED RATE BY ZIP CODE across that geo's ZIP list; ZIPs in two lists excluded from both and footnoted; geo totals reconciled to the campaign total; no column without lists, never estimated.

**Why it's on hold (Matt, 2026-10-09):** neither export maps a ZIP to its geo option. The delivery file's "CAMPAIGNS BY ZIP OPTION" tab carries State | Zipcode | Delivered only; the geo tabs ("TOP 10 GEO", "DETAILS BY FLIGHT") carry per-geo totals only. Getting the lists would mean a linked proposal's targeting groups or a rep pasting each list -- "too many steps." Worth doing only if it can be automated from the existing spreadsheets (e.g. a Premion export that adds a geo column to the ZIP tab). Revisit then.

### Zip/map builder Phase 2: avails-weighted intensity on the zip-area fills
Phase 1 (2026-09-23) replaced `render_map`'s centroid dots with each targeting group's real
ZCTA zip-area polygons, still one flat, categorical color per audience/legend entry — see
`targeting_map.py`'s module docstring and `render_map`'s own docstring for the shipped
mechanism. Explicitly out of scope for Phase 1, per instruction: shading a zip's fill more
or less intensely by what **share of that group's own avails** actually fall in it, the
idea originally raised alongside Phase 1 (recoloring a targeting group in the Easterns
avails/map on 2026-09-23 surfaced the comparison to `render_choropleth`'s own quantile-
ramp choropleth in the attribution report builder). Not started — no design decided yet on
where the per-zip avails weight would even come from (the avails table is a per-GROUP
total, not resolved to a per-zip split today), whether it should blend with or replace the
categorical audience color, or how it'd interact with the existing county-level overlap/
multi-hatch fills, which Phase 1 deliberately left at county granularity. Needs its own
design pass before building, the same way Phase 1 itself got one before landing.

**Already covered by Phase 1, not a separate future step:** the deck-embedded targeting-
map slide (`assembly.place_targeting_map`, fed by the same `targeting_map.render_map` the
standalone Zip/map builder page calls) picked up the real zip-area fills automatically —
there's one `render_map` function, not two, so nothing else needed wiring.

### Attribution report advertiser matching: two pixel-carrying rows silently picks only the first
Found 2026-09-08 auditing the WAEPA export's ADVERTISER tab, which has two rows — one
carrying the `WUSA WAEPA - TEGNA` pixel (4,323 impressions), one carrying no pixel at all
(605,437 impressions, ~99% of the file's total delivery). Checked and confirmed **not a bug
for that file**: `attribution_import.parse_attribution_export` already filters to
pixel-carrying rows before picking `rows[0]` for `client_name`/`advertiser_pixel`/
`market_hint`, so the no-pixel row is correctly excluded regardless of its position in the
sheet, and `advertiser_matching.find_candidates` never touches the raw tab at all — only
those two already-correct fields.

**The latent gap, not reachable by any real export seen so far:** if an export ever has TWO
rows that both carry a pixel, with different client names or different station markets
(a client running campaigns through two different TEGNA stations, each with its own pixel,
in the same export), `rows[0]` after filtering silently picks whichever one happens to sort
first — the second pixel row's name/market is dropped with no warning. Every real file this
app has parsed (MW, Cardinal, WAEPA) has exactly one pixel-carrying row.

**Trigger to investigate:** a client runs two stations and their export actually shows two
pixel rows — until then this is a real, understood gap, not a live bug. If it comes up:
either warn when `len(pixel_rows) > 1` (WAEPA's own multi-RFPID confirm-gate shape is the
precedent — never a hard reject) or, if the two rows are genuinely the same advertiser
split by station, decide whether picking rows[0] is fine as-is (client_name is usually the
same either way) versus concatenating market hints.

### Every generated deck carries every unused slide master and layout — `delete_slide` never prunes them
Found 2026-09-05 building the standalone avails-slide export, which made an existing,
previously-invisible inefficiency impossible to miss.

**Root cause, confirmed:** `assembly.delete_slide` removes a slide's own `<p:sldId>` entry
and relationship — that's its whole job, and it does it correctly (a slide's own unique
media really is dropped, per python-pptx's reachability-based part pruning on save). But
it never touches `presentation.xml`'s `<p:sldMasterIdLst>`, which references **every one of
the master deck's 21 slide masters unconditionally**, regardless of which slides survive.
Each master pulls in its own slide layouts (226 total across all 21) and its own background
images. None of that is reachable-pruned, because the presentation part's own relationship
to each master is never dropped — only a slide's relationship to ITS layout/master would
need to be, and slide deletion doesn't do that either (nor should it blindly, since several
slides can share one master).

**Measured, not estimated:**
- Master deck: 120 slides, 21 masters, 226 layouts, 47.5 MB.
- A typical "extended"-preset proposal (41 slides kept): actually resolves to only 16 of
  the 21 masters via its own slides' `slide_layout.slide_master`, but the saved file still
  carries all 21 -- 32.5 MB, only 32% smaller than the master despite dropping 84 of 125
  slides (67% of them).
- The new standalone avails-slide export (1 slide kept, this feature's own case): uses
  exactly 1 of 21 masters, but the saved file is 14.2 MB -- barely a quarter of the
  master's size for what is genuinely one slide's worth of content.

**Why this matters now and didn't before:** every proposal has always carried some of this
dead weight (a 41-slide proposal wastes ~24%, 5 masters' worth), but it read as normal file
size for a real, image-heavy proposal deck. A ONE-slide export making the same mistake at
~95% waste is what made the pattern legible -- a rep emailing a one-slide prospecting
attachment at 14MB is the kind of thing that gets bounced or ignored, which is what
surfaced this.

**Not attempted here, deliberately -- real, separate work with real risk:** a fix means a
package-level pass, after slide deletion, that determines which masters/layouts are still
reachable from the SURVIVING slides only (via each kept slide's own `slide_layout`/
`slide_master`, not presence in `prs.slide_masters`), prunes the unreachable ones' XML parts
AND removes them from `sldMasterIdLst`/each layout's own `sldLayoutIdLst`, and is re-verified
against `package_check.check_package` and a real COM render on a realistic proposal (not
just the synthetic single-slide case that found this) before trusting it on every deck this
app produces. Masters/layouts are shared, load-bearing infrastructure -- a rendering
regression here would be worse than almost any other bug this app could ship, which is
exactly why this wasn't attempted as a side effect of the standalone-slide feature that
found it.

**Trigger to investigate:** a decision to actually build the pruning pass -- likely
alongside `optimize_deck.py` and `db.prepare_deck_for_upload`, the existing size-management
code this would sit beside, and worth scoping against `assembly.py`'s own slide-deletion
tests (`package_check`, `tests/render_scenarios.py`) as the verification bar.

### Geo intelligence — nearest-location zip assignment when radii overlap
Scoped alongside the standalone map builder, 2026-09-04, also not planned yet — same
reason this file entry exists.

**The problem:** five dealerships, a radius around each, and the radii overlap.
Today a rep either accepts the duplication or hand-assigns zips. Want: assign each
zip to one dealership — nearest, or by drive time — or split the overlap
deliberately by some rule.

**Scoping question asked, not "build this":** what geo data does the app already
have, what would nearest-dealer assignment actually take, and where does it
genuinely need something beyond arithmetic?

**Investigated 2026-09-04:**
- `geo_crosswalk.json.gz` (`geo_resolver.py`, built from three public-domain Census
  files) already carries a lat/lon centroid for every US zip (`_data()["zip_points"]`)
  and `haversine_miles` is already implemented and used by `radius_to_zips`. This is
  exactly what nearest-by-straight-line-distance assignment needs — no new data, no
  new dependency.
- A dealership's own radius origin (a zip or a street address, `geo_def["centers"]`)
  resolves to a point via `geo_resolver.resolve_center` / `geocode_address` (the free,
  keyless Census geocoder already used for radius mode) — but that point isn't
  persisted on the group today, only the resolved zip list is. Re-resolving it for a
  handful of dealership centers at assignment time is cheap (the app already accepts
  ~0.15s/address for up to 20 addresses in radius mode) — not a reason to store it.
  So: **assigning by straight-line ("as the crow flies") nearest is pure arithmetic
  over data the app already holds** — for each zip in the union of overlapping
  radii, compute `haversine_miles` to every dealership's own center, assign to the
  minimum. No AI, no new dependency.
- **Where it genuinely needs something beyond arithmetic:** actual drive time (not
  straight-line distance) requires an external routing service (e.g. a distance-matrix
  API) — a new dependency, likely paid or rate-limited, unlike the free Census
  geocoder this app leans on everywhere else. That's the one real gap, and it's a
  build/cost decision, not a modeling one.
- **Splitting the overlap "by a rule"** (deliberately, rather than winner-take-all
  nearest) is also pure arithmetic once a rule is chosen (e.g. a fixed percentage
  split, or a weighting) — the open part is a business decision about which rule,
  not a technical one.
- **Not yet investigated:** how this interacts with `_touched_counties`/the map's
  overlap-hatch rendering (`targeting_map.py`) once zips are exclusively assigned
  rather than shared — the 2-vs-3-way overlap-fill logic and the "nested radius tiers
  invisible on the map" known limitation (see "Smaller / carry-over" below) both
  assume today's model where a zip can belong to more than one group's resolved set.


Found 2026-09-01 investigating why LiveWell's D2 grid showed the same string in both the
Markets and Geo Label columns (a SEPARATE bug, actually caused by `install_market_lookup()`
ordering and already fixed — see DECISIONS.md). `avails_pdf_import.classify_geography`'s
`_BRACKET_ORIGIN_RE` extracts a radius's center only from a bracketed form (Annapolis's
`"10mi radius [21401]"`); LiveWell's own real documents state the center as a plain,
unbracketed street address (`"277 S Washington St Alexandria VA 22314 5 Mile Radius"`),
which the regex doesn't recognize at all — `radius_origin` comes back `""`, so these
groups never reach real radius-mode geocoding (`resolve_group_geography(GEO_MODE_RADIUS,
...)`) and fall through to the zip-list path (`_resolve_zip_originated_geo`) instead,
using the document's own stated zip list rather than a freshly-geocoded one.

**Deliberately not fixed alongside the labeling work that touches the same regex**, per an
explicit call on this: whether to re-geocode from the real address or keep the document's
own zip list is a judgment call, not an obvious bug — the document's zips are what Premion
actually priced the avails figure against, and swapping in a geocoded list could produce a
DIFFERENT footprint than what was quoted, which is a real risk in the other direction. A
label is display text a rep can fix in one click if it's ever wrong; `resolved_zips` feeds
real reach numbers on a client-facing document, and deserves a more careful decision than
"the regex was already open, might as well."

**Trigger to investigate:** someone decides re-geocoding real-address radius origins is
worth the accuracy trade-off (or confirms the document's own zips should stay authoritative
regardless, closing this without a code change) — likely alongside `geo_targeting_roadmap.md`
if it's built, since that's where this app's other geocoding-vs-document-truth calls live.

### CLOSED (2026-09-23) — "avails slide sometimes renders with only 1 picture, not 3"
Found 2026-08-28, against the OLD pre-map-variant-slide design, where the map was
drawn as an overlay on the STANDARD (photo) template and the slide legitimately
carried three pictures (background, PREMION wordmark, map). The map-variant slide
(assembly.TARGETING_AVAILS_MAP_KEY) redesign superseded that mechanism outright --
the map-variant template carries no stock photo or slide-level wordmark of its own
by design, so "three pictures" stopped being the right expectation for any deck
built against it. Never actually re-investigated as the pre-redesign flake this
entry describes; superseded by the redesign before anyone needed to. A related but
DIFFERENT issue was found and fixed 2026-09-23 (not this one): the active master
deck changed that same day ("Background change for avails," baking a real full-
slide picture onto the map-variant slide), which made `test_targeting_map.py`/
`test_standalone_avails_builder.py` expect the wrong TOTAL picture count -- fixed
by asserting on the map picture's own identity (byte-match / size-match) rather
than a total count, so a future background edit can't cause the same miss again.

### A separate "slow tier" for the full sweep — not now, and scoped to two files only
Measured while gating FLOW_REWORK_PLAN.md Phase 3 (2026-08-28): the full 68-file sweep
is 1431s (24 min), and it's a genuine long tail rather than evenly spread -- the top 10
files are 51% of the wall clock, the bottom 41 (60% of the suite) are 15% of it. Reviewed
file by file: most of the slow ones (`test_group_plan_selection.py`,
`test_group_builder.py`, `test_avails_grid_row_deletion.py`, `test_form_state.py`, etc.)
are real coverage spinning up the actual Streamlit form via `AppTest` -- that startup
cost is the price of testing the real app rather than mocks, not something to split
off or speed up. **Decision: leave the sweep as one command.** If a slow tier is ever
built, it should hold exactly two files, both with a real, separate reason to be slow --
`test_targeting_map.py` (the pathological CPU-bound slowdown below) and
`test_group_geo_resolution.py` (real network calls to the free Census Geocoder, ~0.15s
per address across dozens of addresses -- legitimate, not a bug). Everything else stays
in the one sweep.

### `test_group_plan_selection.py` failed once in a full sweep, passed standalone immediately after — not root-caused
2026-09-01 (later same evening as the settled-clean sweep above): a second full
`run_all.py` sweep (69 files, run for a reason not captured in this note) reported
`test_group_plan_selection.py ... FAIL (43.9s)`, alongside 68 other files passing.
The captured failure tail was only the run's own trailing `use_container_width`
deprecation warnings and `missing ScriptRunContext` noise — the actual assertion
failure line was above the 4000-char tail window and wasn't preserved. A standalone
rerun immediately after, `python tests/test_group_plan_selection.py`, passed clean,
exit 0, every check green including the multi-option/LiveWell-shape scenario. Same
shape as the `test_targeting_map.py` entry above — intermittent, not reproduced on
demand — so tracking it here the same way rather than either dismissing it as noise
or treating one clean rerun as proof it's fixed.

**Run history (tracking frequency, not presence):**
- 2026-09-01 (earlier, gating the $0-phantom-row fix): full sweep — PASS, 46.8s.
- 2026-09-01 (later): full sweep — FAIL, 43.9s, assertion detail not captured;
  standalone immediate rerun — PASS, clean.

**Trigger to investigate:** a third occurrence, or a captured failure with the
actual assertion line intact (rerun a failing sweep with `run_all.py
test_group_plan_selection` alone and capture full output, not just the tail, if
this happens again).

### Known, pre-existing: Tier 2 Annapolis dealer scenario returns two custom audiences

`tests/test_draft_live.py`'s "Auto / real avails table already on the proposal / notes name 2 of 4 makes" (`annapolis_group_selection`) fails "model's first pass respects the one-custom limit unaided" -- the model names two custom (non-RFP-selectable) audiences -- and sometimes "the custom segment is called out (either list)". Seen 2026-10-08 on three runs, and on two more runs with that day's Great Day Washington prompt paragraph removed, so it predates that change: model drift on this scenario, not a code regression. Harmless to a rep -- `apply_draft_to_form` caps custom audiences structurally (keeps the first, names the rest in `unresolved`), which is exactly why the check is worded "unaided". Worth a prompt look only if it starts failing the structural cap too, or spreads to other scenarios.

### Full-sweep chunk 2 flakes: a different file fails each run, passes alone (2026-10-20)

`python tests/run_all.py --chunk 2/8` failed on four of six runs this day, each time on ONE file, never the same one twice running -- `test_intake_area` (three times, once after 9s), `test_feedback` (6s), `test_avails_multi_file` (10s) -- and every one passed standalone immediately after, and the whole chunk passed clean on the other two runs. Replaying the chunk's file order by hand didn't reproduce it, and other chunks never showed it. Files run in separate subprocesses, so this points at state shared OUTSIDE the process (a temp/scratch dir, a cached file, Supabase rows, a port) or an order dependence between chunk 2's files, not in-process bleed. Fast failures (6-10s) suggest a setup step, not a timeout. Next step: have run_all keep each failing file's output, and diff a failing run against a passing one.

### Draft follow-ups: Phases 2 and 3, and the next items to migrate (Phase 1 landed 2026-10-21)

Phase 1 is built: every draft follow-up is a card (`draft_followups.py`, `render_review_list`), "Apply changes" applies patches in code, Undo, answers saved in proposal history. Still to do, already decided:
- **Phase 2 -- free-text "Change...".** A typed answer the code can't parse triggers a targeted redraft of only the affected section, everything else preserved. The section map is `DRAFT_KEY_SECTIONS`; the redraft pass already takes `skip_sections`.
- **Phase 3 -- each rep's usual answers.** Remember what a rep habitually picks (e.g. always accepts retargeting) and offer "apply my usual", or skip asking. Answers are already logged per proposal in `form_json["draft"]["review_answers"]`, keyed by item id; habit needs a stable *kind* key per item (`count_review_items.kind_of` is a start).
- **Phase 1.5 landed 2026-10-22**: negotiated CPM, missing avails, ambiguous markets (and markets not in Target DMAs), prose splits and stand-in segments are cards; model notes repeating a card's topic are dropped; per-line reach notes fold into one card; identical cards across plan options merge into one. Count (`python tests/count_review_items.py`, 23 saved drafts, final Tier 2 run 2026-10-22): **48 cards vs 117 prose (29%)** after identical cards across plan options merge into one (60 vs 123 before merging), from 24 vs 144 (14%) at the start. The target was well over half.
- **What's left is mostly open questions with no plan change behind them** -- most of them are the model's own (103 of 123 in the pre-merge count): creative, measurement/attribution scope, the internal vertical, flight assumptions in the frozen Tier 1 responses (which predate the setup band). Turning those into cards would only add a Dismiss button. Undecided: whether to count those as "cards" (FYI cards are already cards on the page), or to push the model further.
- **Model drift to watch**: Tier 2's date-wording check ("confirm the flight dates" without naming the frame) failed on 1-2 scenarios per full run on 2026-10-21/22, after the review_items prompt text grew. Not a follow-ups check, but possibly nudged by it. And one model FYI still names `rfp_selectable`, against Matt's 2026-10-20 rule that RFP status is never shown.
- Full draft responses are kept on dev and locally (`claude_client.CLAUDE_RESPONSES_PATH`, and `form_json["draft"]["response"]` on dev) so the counts can come from real drafts rather than the test fixtures.

### Response rates as a second audience ranker
Later addition to the usage workbook. Rank segments by performance, not just volume.
Schema is being built to take a second metric column without a migration.

---

## Smaller / carry-over

- **`test_group_scenarios.py --render`'s map check still counts three pictures** ("background,
  PREMION wordmark, map") and fails on every scenario. The map is on the slide; the map-variant
  template has no wordmark image (see the CLOSED 2026-09-23 entry above). Same fix the other two
  suites got that day: assert on the map picture's own identity, not a total count. Only runs
  under `--render`, which the gate doesn't use -- not urgent (Matt, 2026-10-02).

- **Different budgets for different date ranges within one flight, stated in the notes
  ("$5K a month through October, then $8K a month after") — explicitly out of scope.**
  Surfaced deciding FLOW_REWORK_PLAN.md Phase 6's flight-ownership rule (avail fills the
  dates, rep revises in the band, drafting only ever seeds an empty flight or flags a
  disagreement — never reshapes it). Real, but rare, and it's a different kind of problem
  than flight ownership: it's about the PLAN BUILD (one line splitting into several,
  each keyed to its own sub-range of the flight) and the allocation algorithm (which
  today prices one line against the whole flight, never a date-scoped slice of it), not
  about who owns the frame. Not worth reshaping the drafting flow or
  `resolve_drafted_lines`'s waterfall around a case this narrow. **Trigger:** a real
  proposal needs it and the workaround (a rep splitting the line by hand into two rows,
  each covering its own portion of the flight via Section E's own per-row Flight text)
  turns out to be more than an occasional inconvenience.
- **Per-period avails rates, deferred until a real document needs them.** FLOW_REWORK_PLAN.md
  Phase 2's avails-import freeze derives `avails_monthly` from one flat daily rate (the
  document's own total ÷ its own day count), not from `AvailsGroup.periods`' real per-row
  figures, even for a monthly-broken-out document. Measured against every real document on
  hand (Capital Media's four rows): a per-period rate model is numerically identical to the
  flat one, so building it now would add a second rate model for zero observed effect.
  **Trigger:** a real document is found whose periods genuinely disagree with their own
  implied flat rate (Wilmington's real per-audience monthly figures are the closest
  candidate on hand, but haven't been checked against this specific question).
- **Day-prorating a plan row's own cost/impressions for a partial month** — explicitly out
  of Phase 2's scope, belongs with Phase 3's per-section basis override. A Monthly-breakout
  row's stored Cost is a rate a client signs per month; scaling it by a day fraction for a
  partial first/last month would silently rewrite priced money with no row ever "rewritten,"
  the exact hazard the flight-change guard exists to catch. See FLOW_REWORK_PLAN.md.
- **A finer per-month "Adjust to plan dates" control.** The current action (D2's avails
  divergence panel) is one button per group — it reduces the document's own frozen daily
  rate across the plan's ACTIVE days as a whole, not a per-month override a rep could tune
  month by month. Revisit only if a real proposal needs the avails figure adjusted for some
  months but not others within the same group.
- **Harrisburg customization track** — stubbed and minimal; fill in when Harrisburg
  proposals actually diverge from DC.
- **AM-format media plan table** — the Deliverable/Rate column style from the Capital One
  Hall example. Only matters for AM-only proposals.
- **"Add external proposal"** — filing decks the app never generated. Open question
  whether these belong here at all versus SharePoint, since a row without a recipe loses
  the reload/revise value.
- **Media plan pagination** — deliberately unbuilt until a plan exceeds ~16 rows.
- **Five DMAs with no profile slide** (Honolulu, Palm Springs, Anchorage, Fairbanks,
  Juneau) — gap in Premion's source deck; worth asking them to author.
- **Deck storage retention** — old master deck versions are kept forever for
  rebuild-as-presented, growing ~44 MiB per update against a 1 GB tier. Needs a policy
  before it's urgent.
- **Feedback loop fast-follows.** The core loop shipped 2026-08-23 (sidebar popover,
  state capture, `Feedback reports` admin page — see CLAUDE.md). Two things deliberately
  deferred out of that first pass: an optional screenshot attachment (state capture alone
  covers most of the reproduction value); and loading a report directly into the form the
  way a History entry does (the captured state is a curated subset -- `targeting_groups`,
  `plan_options`, the scalar Section A/flight fields -- not the full `form_json` recipe a
  rebuild needs, so "load into form" needs either a richer capture or an explicit
  partial-restore UI, not a small addition to what's there now).
- **Attribution Report Builder Phase 9 — multi-dealer group reports.** Gated on a real
  multi-dealer group report set (several dealers' website/Polk/Analyst files, one group,
  one period) — don't design against synthetic data. See ATTRIBUTION_REPORT_PLAN.md's
  "Deferred, named for continuity" section for the full spec and open questions.
- **Auto-Sales Analyst follow-ups (facts JSON landed 2026-09-30, see
  ATTRIBUTION_REPORT_PLAN.md).** (1) Pipeline Value: the July 17 copy of the Analyst's own
  code sums the estimated value of EVERY shopped VDP (sold, available and unconfirmed);
  the JSON reports app_build 2026.09.23, so confirm the calculation hasn't changed, then
  decide whether the prompt may describe it rather than only quote it by name.
  (2) Halo-group prefill from the Analyst's `sites` needs a dealer-name mapping (its names
  are domain-derived, Polk's aren't).
- **Known limitation: nested radius tiers are invisible on the targeting map.** A real
  Annapolis Cars document (RFPID-253813) sells each of 4 audiences as a 10-mile radius
  PLUS a 5-mile radius, the 5-mile zip set a strict subset of the 10-mile one. `_touched_
  counties` correctly treats one audience's several groups as one entity (never a false
  self-overlap), but the map has no way to show a nested inner tier: both radii paint in
  the audience's one color, no boundary separates them, and the dots for the 5mi ring look
  identical to the 10mi ring's. **Client-facing consequence:** a rep sells a 5-mile core
  inside a 10-mile buy and the map shows one undifferentiated shape — a client can't tell
  the two tiers apart from the picture, only from the avails table beside it. Confirmed by
  rendering the real document (2026-08-23); deliberately not designed or fixed yet —
  report-only per that session's own decision. Any fix needs a way to show relative
  containment (a lighter/darker shade per radius tier? a second, smaller dot?) without
  reopening the "no filled region, only real avails" rule `targeting_map.py`'s own
  docstring already settled.

---

## Suggested order

Andrea's live bugs, the avails PDF importer, the UX sweep, % SOV, the co-viewing
coefficient, audience usage ingestion (version 1 active in production since 2026-08-21),
the feedback loop's core (2026-08-23) and the slide vault (2026-09-02, see CLAUDE.md) have
all shipped since this was last ordered. Next up (the GitHub Actions sweep shipped 2026-10-29; its first CI run is pending a push):
the avails-split bug, and the flaky `test_draft_followups.py` failure. After that, pick from "Smaller / carry-over" above, or from a fresh priority
conversation.
