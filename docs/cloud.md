# Cloud sessions (Claude Code on the web)

How to run the whole toolkit from a Claude Code cloud session, with nothing on your own computer: what runs where,
how the environment is set up, the workflow for one video, how credentials are kept, how to share a render, and what
does not work yet. Everything here was run in cloud sessions on 2026-11-29 and again on 2026-12-11; the results
are in "What was tested".

## What runs where

| Work | Where | How it is reached |
|------|-------|-------------------|
| Remotion render, FFmpeg, moviepy, QC, captions alignment | the session's container (4 CPU, 15 GB RAM, no GPU) | locally |
| Images (FLUX.2), image edit (Qwen), upscale (RealESRGAN), music (ACE-Step), video clips (LTX-2) | your Modal apps | HTTPS web endpoints, `MODAL_*_ENDPOINT_URL` |
| Voice (TTS) and word timing (Scribe) | ElevenLabs | `api.elevenlabs.io`, `ELEVENLABS_API_KEY` (or a network secret, below) |
| Inputs and outputs of the GPU jobs, finished renders, project backups | your Cloudflare R2 bucket | S3 API, `R2_*` variables |

The container is thrown away when the session ends. Anything worth keeping goes to git (toolkit changes) or to R2
(projects and renders, which git ignores).

## The environment (set once)

The cloud environment, named after the repository (`agent-video-toolkit`), holds:

| Setting | Value | Why |
|---------|-------|-----|
| Network | unrestricted | Modal endpoints, R2, ElevenLabs, Google Fonts, npm and PyPI |
| `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET_NAME` | variables | R2 signs requests in the client, so the key has to be in the container |
| `MODAL_FLUX2_ENDPOINT_URL`, `MODAL_IMAGE_EDIT_ENDPOINT_URL`, `MODAL_UPSCALE_ENDPOINT_URL`, `MODAL_MUSIC_GEN_ENDPOINT_URL`, `MODAL_LTX2_ENDPOINT_URL` | variables | the deployed Modal apps |
| `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID` | variables | the key, or a placeholder when the key is a network secret |
| ElevenLabs API key (optional) | network secret on `api.elevenlabs.io`, header `xi-api-key` | the proxy adds the real key to every request, so it never sits in the container |
| `REMOTION_CHROME` | `/home/user/agent-video-toolkit/scripts/cloud-chrome.sh` | Remotion's Chrome through the proxy (below) |
| Setup script | finds the checkout, runs `scripts/cloud-setup.sh` | installs everything from the lockfiles |

The repository is checked out at `/home/user/<repository name>`, so `REMOTION_CHROME` and the setup script name
the folder. Rename the repository and both have to follow: on 2026-12-11 the stored script still looked for
`claude-code-video-toolkit`, did nothing, and the variable pointed at a file that did not exist. The script now in
the environment:

```bash
export PATH="$HOME/.local/bin:$PATH"
for d in agent-video-toolkit claude-code-video-toolkit; do
  if [ -f "$d/uv.lock" ]; then cd "$d" || exit 0; break; fi
done
[ -f uv.lock ] || exit 0
if [ -f scripts/cloud-setup.sh ]; then
  bash scripts/cloud-setup.sh
else   # a branch from before the cloud scripts: the core only
  uv sync --locked --extra modal --extra youtube --extra prosody --extra mcp --extra vision || true
  for d in templates/*/; do
    if [ -f "$d/package-lock.json" ]; then (cd "$d" && npm ci --no-audit --no-fund --loglevel=error) || true; fi
  done
fi
exit 0
```

Variables are edited in the environment's settings on claude.ai, never in the repository; `.env` stays out of git
and is not needed in a cloud session.

### What the setup script installs

`scripts/cloud-setup.sh` runs as root on every fresh container, before Claude starts: 40 to 60 seconds on a fresh
container, 42 seconds when run again in a working session:

- uv (pinned to 0.11.32 if missing), then `uv sync --locked` with the `modal`, `youtube`, `prosody`, `mcp` and
  `vision` extras: Python 3.12 and every package at the version in `uv.lock`. Not `whisper`: torch is several GB and
  Scribe writes the captions.
- `npm ci` in every template that has a `package-lock.json`: Remotion 4.0.547 and React at their locked versions.
- `npm ci` in `playwright/`, then links its `playwright` and `playwright-core` to the image's Playwright 1.63,
  whose Chromium is preinstalled. The lockfile's 1.57 would look for a browser the image does not have.
- FFmpeg only if the image lacks it (it ships 6.1.1). Node comes from the image (22.x).

It never fails the session start: a step that fails is reported and the rest carry on. Run it again by hand at any
time with `bash scripts/cloud-setup.sh`, or `--check` to see what it would do. It cannot restore projects from R2
(a setup script cannot read the environment's variables); `tools/r2.py pull-project` does that inside the session.

### Why Remotion needs `REMOTION_CHROME`

Remotion starts Chrome with `--no-proxy-server`. A cloud session can only reach the internet through its HTTPS
proxy, so anything the page fetches at render time (`@remotion/google-fonts`, a remote `<Img>`) fails, and the
render with it: on 2026-11-29 the request waited for the 30 s `delayRender` timeout, on 2026-12-11 it was refused
in about 15 s with `net::ERR_CERT_AUTHORITY_INVALID` on `fonts.gstatic.com`. `scripts/cloud-chrome.sh` drops
those switches, gives Chrome the session's `HTTPS_PROXY`, and runs the image's preinstalled headless Chrome (so no
project downloads its own 100 MB browser); the same still then rendered in 4 s. TLS stays verified through the
proxy CA in the NSS store. Every template's `remotion.config.ts` uses `REMOTION_CHROME` when it is set and the file
exists, and changes nothing otherwise. For a command outside a template, pass
`--browser-executable="$REMOTION_CHROME"`.

## One video, start to finish

```bash
# 0. In a new session: check, restore a project you backed up and a brand kept out of git
uv run tools/verify_setup.py
uv run tools/r2.py pull-project my-video && (cd projects/my-video && npm ci)
uv run tools/r2.py pull-dir brands/my-brand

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
# (leave --project out here: with it, --fix also rewrites the project's audio files in place)

# 5. Share and keep
uv run tools/r2.py share projects/my-video/out/video.loudnorm.mp4 --prefix renders/my-video
uv run tools/r2.py push-project my-video
```

Review a scene without Remotion Studio: Studio runs on the container's own `localhost`, which your browser cannot
open. Render stills (`npx remotion still ... --frame=N`) and a contact sheet (`uv run tools/contact_sheet.py
out/video.mp4 --count 12`) and Claude looks at them; you watch the R2 link.

Pass `--concurrency=4` to renders: by default Remotion uses 2 of the container's 4 CPUs. A 30 s 1080p video
renders in about 40 s at 4 (36 s for the 2026-12-11 sample, with an LTX clip and Google Fonts).

## Credentials

- **ElevenLabs**: two ways, both tested. As a plain variable, `ELEVENLABS_API_KEY` holds the key (this
  environment on 2026-12-11). Safer: save the key as a network secret on `api.elevenlabs.io` with the header
  `xi-api-key` in the environment's settings, and set the variable to a placeholder such as `proxy-injected`; the
  proxy then adds the real key to each request and the key never sits in the container (tested 2026-11-29 with
  curl and `voiceover.py`).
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

## Brands, kits and other private folders: `push-dir` and `pull-dir`

```bash
uv run tools/r2.py push-dir brands/my-brand                 # new and changed files, under the same path
uv run tools/r2.py pull-dir brands/my-brand                 # in a new session: bring them back
uv run tools/r2.py pull-dir kits/my-kit --dry-run           # what would come down
```

A public fork must not carry a private brand or kit, so keep them in R2 as loose objects under their own path.
`pull-dir` adds the folder to `.git/info/exclude` (on this machine only, never committed) when git would otherwise
track it, so it cannot be committed by accident. Files are compared by size and MD5 and only changed ones move,
eight at a time: a 20-file brand comes down in 4 s, against 43 s one file at a time through the proxy. Keys that
would land outside the folder, absolute keys and installs such as `node_modules` are skipped.

## Keeping projects between sessions

`projects/` is gitignored, and the container goes when the session does. `uv run tools/r2.py push-project NAME`
uploads `projects/NAME` as `projects/NAME.tar.gz` (without `node_modules` and render stills; finished videos are
kept). `pull-project NAME` restores it and refuses to overwrite an existing folder unless `--force`. A round trip
was checked file by file with checksums.

## What was tested

| Piece | 2026-11-29 | 2026-12-11 |
|-------|------------|------------|
| `uv sync --locked` with five extras; imports of cv2, parselmouth, mcp, googleapiclient, modal, moviepy | works | works |
| `npm ci` in the Remotion templates and `playwright/` | works, about 6 s each | works, about 6 s each |
| `scripts/cloud-setup.sh`, run from the folder that holds the checkout | works | works, 42 s, all steps ok |
| Remotion render with Google Fonts | works with `REMOTION_CHROME`; times out without it | works with it; fails in 15 s without it (certificate error) |
| Remotion render of a 30 s 1080p video at `--concurrency=4` | about 40 s | 36 s |
| Playwright Chromium (1.63 through the setup script's link), `qc.py --layout` | works | works |
| ElevenLabs TTS (`voiceover.py`) and Scribe (`captions.py`) | works, key as a network secret | works, key as a variable; free tier |
| Modal FLUX.2 (FLUX.2-klein-9B) | works; 47 s cold, 4 s warm | works; 23 s cold, 5 to 6 s warm |
| Modal image edit (Qwen-Image-2.1) | works; 65 s | works; 43 s, and the result comes back smaller (928x1152 from 1024x1280) |
| Modal upscale, `general` model | works; 7 s | works; 17 s for 2x of 1024x1280 |
| Modal upscale, `photo` model | **fails** on the server (below) | not retried |
| Modal music (ACE-Step) | works; 40 s for 34 s of music | works; 26 s for 31 s of music |
| Modal LTX-2 image to video (LTX-2.5) | works; 201 s for 5 s at 1024x576 | works; 158 s for 5 s at 768x960: a request held open 2.5 minutes passes the proxy |
| GPU results moved through R2, and their objects removed afterwards | works | works; nothing left in the bucket |
| R2 list, upload, presigned GET, range GET, delete; unsigned GET refused | works | works |
| `tools/r2.py` share, url, ls, rm, push-project, pull-project | works | works; a restored project was identical |
| `tools/r2.py` push-dir, pull-dir | (not written yet) | works, including the refusals |
| Modal CLI (`modal deploy`, `modal app list`, `modal_setup.py`) | **blocked** (below) | **blocked**: "Could not connect to the Modal server" after 57 s |
| Python test suite | 3 failures, as on the untouched tree; the rest pass | 500 tests: the same 3 failures (also on the untouched base commit), 56 skipped, the rest pass |
| JS tests, the `lib/` type check, ruff, the Remotion version check | pass | pass |

Each date's sample video used every working piece. 2026-11-29 (`projects/sciatica-explainer`): about $0.23 of
Modal and about 1,200 ElevenLabs characters. 2026-12-11 (`projects/sciatica-leg-pain`): $0.17 of Modal (LTX-2
$0.11, image edit $0.03, FLUX.2 $0.02, music $0.01, upscale $0.005), 402 characters of voice and a minute of Scribe.
The finished render was transcribed again with Scribe to check sync: every word checked landed within 27 ms of its
place in the timeline.

## Limitations and blockers

1. **Modal apps cannot be deployed from a cloud session.** The Modal client talks gRPC to `api.modal.com`, and it
   does not get through the session proxy: `modal app list` with a token answers "Could not connect to the Modal
   server" (both dates). So `modal deploy`, `tools/modal_setup.py`, Modal logs and the Modal half of
   `verify_setup.py --remote` only work from somewhere else (your computer once, a Codespace, or a CI job with a
   Modal token). After a deploy elsewhere, put the printed URL into the environment's variables. Calling apps that
   are already deployed works.
2. **Apps not deployed**: Qwen3-TTS, SadTalker, SoulX and ProPainter (watermark removal) have no endpoint, so
   `qwen3_tts.py`, `sadtalker.py`, `soulx.py` and `dewatermark.py --cloud modal` cannot run. ElevenLabs covers voice.
3. **`upscale.py --model photo` fails on the deployed app**: `docker/modal-upscale/app.py` loads every model into
   an `RRDBNet`, but the `photo` weights (`realesr-general-x4v3`) are an `SRVGGNetCompact`, so loading the state dict
   fails. `general` and `anime` are unaffected. The fix needs a redeploy, so blocker 1 applies. `general` also
   smooths skin; at 1080p a 1280 px source does not need it.
4. **Licences of what is deployed**: FLUX.2-klein-9B and Qwen-Image-2.1 are non-commercial; LTX-2.5 is under the
   LTX-2.x Community License (free below $10M annual revenue, `docs/ltx2.md`); the ElevenLabs free tier requires
   attribution and excludes commercial use. For client work, redeploy FLUX.2 with the default klein-4B
   (Apache-2.0) and image edit with Qwen-Image-Edit-2511 (Apache-2.0), and use a paid ElevenLabs plan.
5. **No GPU in the container**: local whisper captions (`--extra whisper`) and local `dewatermark.py` are not set
   up; use Scribe and Modal.
6. **Blender and Manim are not installed** (both optional). Ubuntu 24.04's Blender is 4.0 and the toolkit needs 4.2
   or later; neither was tried here.
7. **YouTube upload is untested**: `youtube_upload.py --auth` opens a browser for OAuth, which a cloud session does
   not have.
8. **Not tested for lack of keys**: Ideogram 4 (`IDEOGRAM_API_KEY`, so `/thumbnail` stops), RunPod, 60db (whose
   WebSocket transport the proxy would not carry anyway).
9. **Remotion Studio** is not reachable from your browser (container `localhost`); review with stills, contact
   sheets and the R2 link.
10. **QC on a project without a template config**: `qc.py --project` counts `public/audio/music.mp3` as a scene and
    flags it as louder than the voice even when the composition plays it quietly, and `--fix` with `--project`
    rewrites the project's audio files in place (originals in `.qc-backup/`). Normalise a render with `--render`
    alone.
11. **Pre-existing test failures**: `test_howto_timing` (2) and `test_lecture` (1) fail here on the untouched base
    commit too.
12. **Until this branch is on the default branch**, a new session's checkout has no `scripts/cloud-setup.sh` or
    `scripts/cloud-chrome.sh`: the environment's script falls back to `uv sync` and the templates' `npm ci`,
    Playwright is not linked, and `REMOTION_CHROME` names a missing file, so templates ignore it and a render that
    loads Google Fonts fails. The environment's new setup script is unproven on a fresh container until the next
    new session starts on it.
13. **Smaller gaps**: every `uv run` prints a deprecation warning for `UV_NATIVE_TLS`, which the session image
    sets (harmless). `locate_watermark.py` calls ImageMagick 7's `magick`; the image has ImageMagick 6.9.
    The moviepy skill's sample code loads a macOS font path; use `fc-list` for one in the container (Inter, DejaVu).
    The agent skill in `skills/video-toolkit/` looks for the toolkit under `$HOME` (`/root` here); set
    `VIDEO_TOOLKIT_ROOT=/home/user/agent-video-toolkit` for an agent that starts elsewhere. LTX-2.5 clips come with
    a generated soundtrack: play them `muted`.

## Fixes made while testing

- `flux2.py`, `image_edit.py`, `ltx2.py` and `music_gen.py` printed "Saved" and exited 0 when the download of a
  result failed (an output folder that did not exist was enough). They now report the failure, return an error and
  leave the paid result in R2 with its key, so it can still be fetched; `download_from_url` creates the folder.
- The templates' `remotion.config.ts` read `REMOTION_CHROME` (above).
- `qc.py --layout` judged burned captions against the scene behind their pill, because the browser's hit test skips
  layers with `pointer-events: none`, which `Captions` sets. The checker now makes the measured text's own layers
  hit-testable while it measures, so caption contrast is read against the pill (7.8:1 on the 2026-12-11 sample,
  where it had reported 1.6:1).
- `tools/r2.py` gained `push-dir` and `pull-dir`.
