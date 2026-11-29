# Cloud sessions (Claude Code on the web)

How to run the whole toolkit from a Claude Code cloud session, with nothing on your own computer: what runs where,
how the environment is set up, the workflow for one video, how credentials are kept, how to share a render, and what
does not work yet. Everything here was run in a cloud session on 2026-11-29; the results are in "What was tested".

## What runs where

| Work | Where | How it is reached |
|------|-------|-------------------|
| Remotion render, FFmpeg, moviepy, QC, captions alignment | the session's container (4 CPU, 15 GB RAM, no GPU) | locally |
| Images (FLUX.2), image edit (Qwen), upscale (RealESRGAN), music (ACE-Step), video clips (LTX-2) | your Modal apps | HTTPS web endpoints, `MODAL_*_ENDPOINT_URL` |
| Voice (TTS) and word timing (Scribe) | ElevenLabs | `api.elevenlabs.io`, key injected by the session proxy |
| Inputs and outputs of the GPU jobs, finished renders, project backups | your Cloudflare R2 bucket | S3 API, `R2_*` variables |

The container is thrown away when the session ends. Anything worth keeping goes to git (toolkit changes) or to R2
(projects and renders, which git ignores).

## The environment (set once)

The cloud environment `claude-code-video-toolkit` holds:

| Setting | Value | Why |
|---------|-------|-----|
| Network | unrestricted | Modal endpoints, R2, ElevenLabs, Google Fonts, npm and PyPI |
| `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET_NAME` | variables | R2 signs requests in the client, so the key has to be in the container |
| `MODAL_FLUX2_ENDPOINT_URL`, `MODAL_IMAGE_EDIT_ENDPOINT_URL`, `MODAL_UPSCALE_ENDPOINT_URL`, `MODAL_MUSIC_GEN_ENDPOINT_URL`, `MODAL_LTX2_ENDPOINT_URL` | variables | the deployed Modal apps |
| `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID` | variables | the SDK wants a key present |
| ElevenLabs API key | network secret on `api.elevenlabs.io` (`xi-api-key`) | the proxy adds the real key to every request |
| `REMOTION_CHROME` | `/home/user/claude-code-video-toolkit/scripts/cloud-chrome.sh` | Remotion's Chrome through the proxy (below) |
| Setup script | runs `scripts/cloud-setup.sh` | installs everything from the lockfiles |

Variables are edited in the environment's settings on claude.ai, never in the repository; `.env` stays out of git
and is not needed in a cloud session.

### What the setup script installs

`scripts/cloud-setup.sh` runs as root on every fresh container, before Claude starts, in about 40 to 60 seconds:

- uv (pinned to 0.11.32 if missing), then `uv sync --locked` with the `modal`, `youtube`, `prosody`, `mcp` and
  `vision` extras: Python 3.12 and every package at the version in `uv.lock`. Not `whisper`: torch is several GB and
  Scribe writes the captions.
- `npm ci` in every template that has a `package-lock.json`: Remotion 4.0.544 and React at their locked versions.
- `npm ci` in `playwright/`, then links its `playwright` and `playwright-core` to the image's Playwright 1.63,
  whose Chromium is preinstalled. The lockfile's 1.57 would look for a browser the image does not have.
- FFmpeg only if the image lacks it (it ships 6.1.1). Node comes from the image (22.x).

It never fails the session start: a step that fails is reported and the rest carry on. Run it again by hand at any
time with `bash scripts/cloud-setup.sh`, or `--check` to see what it would do. It cannot restore projects from R2
(a setup script cannot read the environment's variables); `tools/r2.py pull-project` does that inside the session.

### Why Remotion needs `REMOTION_CHROME`

Remotion starts Chrome with `--no-proxy-server`. A cloud session can only reach the internet through its HTTPS
proxy, so anything the page fetches at render time (`@remotion/google-fonts`, a remote `<Img>`) waits until the
30 s `delayRender` timeout and the render fails. `scripts/cloud-chrome.sh` drops those switches, gives Chrome the
session's `HTTPS_PROXY`, and runs the image's preinstalled headless Chrome (so no project downloads its own 100 MB
browser). TLS stays verified through the proxy CA in the NSS store. Every template's `remotion.config.ts` uses
`REMOTION_CHROME` when it is set and the file exists, and changes nothing otherwise. For a command outside a
template, pass `--browser-executable="$REMOTION_CHROME"`.

## One video, start to finish

```bash
# 0. In a new session: check, and restore a project you backed up
uv run tools/verify_setup.py
uv run tools/r2.py pull-project my-video && (cd projects/my-video && npm ci)

# 1. Plan: /video, then write one .txt per scene in public/audio/scenes/
uv run tools/copy_lint.py projects/my-video/public/audio/scenes/*.txt

# 2. Pictures and music on Modal (the results come back through R2)
uv run tools/flux2.py --cloud modal --prompt "..." --width 1280 --height 720 -o projects/my-video/public/images/a.png
uv run tools/ltx2.py --input projects/my-video/public/images/a.png --prompt "..." -o projects/my-video/public/video/a.mp4
uv run tools/music_gen.py --cloud modal --duration 34 --prompt "..." -o projects/my-video/public/audio/music.mp3

# 3. Voice and word timing on ElevenLabs
uv run tools/voiceover.py --scene-dir projects/my-video/public/audio/scenes --json
uv run tools/captions.py projects/my-video/public/audio/scenes --engine scribe

# 4. Check, render, check again, normalise
uv run tools/qc.py --project projects/my-video --layout --composition MyComposition
(cd projects/my-video && npx remotion render src/index.ts MyComposition out/video.mp4 --concurrency=4)
uv run tools/qc.py --render projects/my-video/out/video.mp4 --fix          # writes video.loudnorm.mp4 at -14 LUFS

# 5. Share and keep
uv run tools/r2.py share projects/my-video/out/video.loudnorm.mp4 --prefix renders/my-video
uv run tools/r2.py push-project my-video
```

Review a scene without Remotion Studio: Studio runs on the container's own `localhost`, which your browser cannot
open. Render stills (`npx remotion still ... --frame=N`) and a contact sheet (`uv run tools/contact_sheet.py
out/video.mp4 --count 12`) and Claude looks at them; you watch the R2 link.

Pass `--concurrency=4` to renders: by default Remotion uses 2 of the container's 4 CPUs. A 30 s 1080p video
renders in about 40 s at 4.

## Credentials

- **ElevenLabs**: the proxy injects the real key, tested with a placeholder key in both curl and `voiceover.py`.
  So the `ELEVENLABS_API_KEY` variable can hold a placeholder such as `proxy-injected` instead of the real key,
  which then never sits in the container. Recommended; change it in the environment settings.
- **R2**: S3 signatures are computed in the client, so the access key has to be a variable. Use an R2 API token
  scoped to this one bucket with Object Read and Write, so a leaked key reaches nothing else.
- **Modal endpoints**: the deployed web endpoints take no token. Anyone who has a URL can run jobs on your Modal
  account, so treat the URLs as secrets.
- Nothing secret is written to the repository, `.env` or logs by the toolkit. `logs/` and `projects/` are
  gitignored.

## Sharing renders: `tools/r2.py`

```bash
uv run tools/r2.py share out/video.mp4 --prefix renders/my-video          # upload, print a 7 day link
uv run tools/r2.py share out/video.mp4 --expires 2h --download            # a link that saves instead of plays
uv run tools/r2.py url renders/my-video/video.mp4 --expires 7d            # sign a fresh link later
uv run tools/r2.py ls renders/
uv run tools/r2.py rm renders/my-video/old.mp4
```

The bucket stays private: a bare object URL is refused. A presigned link lets anyone who has it download that one
object until it expires, at most 7 days (the S3 signature limit); `url` signs a new one at any time. Links serve
`video/mp4` with range requests, so they play in a browser. For links that never expire you would make the bucket
(or a prefix) public through an `r2.dev` or custom domain in the Cloudflare dashboard; that is not set up.

## Keeping projects between sessions

`projects/` is gitignored, and the container goes when the session does. `uv run tools/r2.py push-project NAME`
uploads `projects/NAME` as `projects/NAME.tar.gz` (without `node_modules` and render stills; finished videos are
kept). `pull-project NAME` restores it and refuses to overwrite an existing folder unless `--force`. A round trip
was checked file by file with checksums.

## What was tested (2026-11-29)

| Piece | Result |
|-------|--------|
| `uv sync --locked` with five extras; imports of cv2, parselmouth, mcp, googleapiclient, modal, moviepy | works |
| `npm ci` in all 7 Remotion templates and `playwright/` | works, about 6 s each |
| Remotion render of product-demo, sprint-review-v2 (Google Fonts) and the sample video | works with `REMOTION_CHROME`; Google Fonts time out without it |
| Playwright Chromium, `qc.py --layout` | works after the setup script's link |
| ElevenLabs TTS (`voiceover.py`) and Scribe (`captions.py`) | works; free tier, 10,000 characters a month |
| Modal FLUX.2 | works; 47 s cold, 4 s warm; deployed model is FLUX.2-klein-9B |
| Modal image edit | works; 65 s; deployed model is Qwen-Image-2.1 |
| Modal upscale, `general` model | works; 7 s |
| Modal upscale, `photo` model | **fails** on the server (see below) |
| Modal music (ACE-Step) | works; 40 s for 34 s of music, instrumental |
| Modal LTX-2 image to video | works; 201 s for 5 s at 1024x576; deployed model is LTX-2.5 |
| R2 list, upload, presigned GET, range GET, delete; unsigned GET refused | works |
| `tools/r2.py` share, url, ls, rm, push-project, pull-project | works |
| Modal CLI (`modal deploy`, `modal app list`, `modal_setup.py`) | **blocked** (see below) |
| Python test suite (455 tests) | 3 failures, which happen on the untouched tree too; 62 skipped; the rest pass |
| JS tests and template type-checks (CI's) | pass |

The sample video `projects/sciatica-explainer` used all of the working pieces; its Modal spend was about $0.23
(LTX-2 $0.14, image edit $0.04, FLUX.2 $0.03, music $0.01, upscale under $0.01) and about 1,200 ElevenLabs
characters.

## Limitations and blockers

1. **Modal apps cannot be deployed from a cloud session.** The Modal CLI talks gRPC to `api.modal.com`, which the
   session proxy does not carry: `modal app list` with a token answers "Could not connect to the Modal server".
   So `modal deploy`, `tools/modal_setup.py`, Modal logs and the Modal half of `verify_setup.py --remote` only work
   from somewhere else (your computer once, or a CI job with a Modal token). After a deploy elsewhere, put the
   printed URL into the environment's variables. Calling apps that are already deployed works.
2. **Apps not deployed**: Qwen3-TTS, SadTalker, SoulX and ProPainter (watermark removal) have no endpoint, so
   `qwen3_tts.py`, `sadtalker.py`, `soulx.py` and `dewatermark.py --cloud modal` cannot run. ElevenLabs covers voice.
3. **`upscale.py --model photo` fails on the deployed app**: `docker/modal-upscale/app.py` loads every model into
   an `RRDBNet`, but the `photo` weights (`realesr-general-x4v3`) are an `SRVGGNetCompact`, so loading the state dict
   fails. `general` and `anime` are unaffected. The fix needs a redeploy, so blocker 1 applies.
4. **Licences of what is deployed**: FLUX.2-klein-9B and Qwen-Image-2.1 are non-commercial; LTX-2.5 is under the
   LTX-2.x Community License (free below $10M annual revenue, `docs/ltx2.md`); the ElevenLabs free tier requires attribution and excludes commercial use. For client
   work, redeploy FLUX.2 with the default klein-4B (Apache-2.0) and image edit with Qwen-Image-Edit-2511
   (Apache-2.0), and use a paid ElevenLabs plan.
5. **No GPU in the container**: local whisper captions (`--extra whisper`) and local `dewatermark.py` are not set
   up; use Scribe and Modal.
6. **Blender and Manim are not installed** (both optional). Ubuntu 24.04's Blender is 4.0 and the toolkit needs 4.2
   or later; neither was tried here.
7. **YouTube upload is untested**: `youtube_upload.py --auth` opens a browser for OAuth, which a cloud session does
   not have.
8. **Not tested for lack of keys**: Ideogram 4 (`IDEOGRAM_API_KEY`), RunPod, 60db.
9. **Remotion Studio** is not reachable from your browser (container `localhost`); review with stills, contact
   sheets and the R2 link.
10. **`qc.py --layout` false positives**: caption words can be reported as low contrast while their pill is fading
    in, because the checker then samples the scene behind it. Look at the frame before acting on it.
11. **Pre-existing test failures**: `test_howto_timing` (2) and `test_lecture` (1) are off by a frame or two here,
    with or without these changes.
12. **The setup script is unproven on a fresh container** until the next new session on this environment, and
    `scripts/cloud-setup.sh` exists only once this branch is on the default branch. Until then the environment's
    script falls back to `uv sync` and the templates' `npm ci`, and `REMOTION_CHROME` is ignored.

## Fixes made while testing

- `flux2.py`, `image_edit.py`, `ltx2.py` and `music_gen.py` printed "Saved" and exited 0 when the download of a
  result failed (an output folder that did not exist was enough). They now report the failure, return an error and
  leave the paid result in R2 with its key, so it can still be fetched; `download_from_url` creates the folder.
- The templates' `remotion.config.ts` read `REMOTION_CHROME` (above).
