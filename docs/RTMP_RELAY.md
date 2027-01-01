# RTMP Relay Captioner

Take a live RTMP feed (OBS / a hardware encoder), caption it with live ASR, and
re-stream a coherent A/V output **with the captions embedded as CEA-608/708
closed captions in the H.264 SEI** — the form **YouTube Live** ingests.

```
OBS / encoder ──push rtmp──▶ mediamtx :1935 ──pull──▶ MicroCaption ──push rtmp──▶ YouTube
                             (RTMP server)            (caption + re-mux)          (Live)
```

> **YouTube only.** Twitch does **not** ingest embedded closed captions; only
> YouTube Live reliably reads CEA-608/708 from the RTMP H.264 SEI.

## One-time setup

Receiving an RTMP *push* needs an RTMP server in front (GStreamer's `rtmp2src`
only *pulls*). We use [mediamtx](https://github.com/bluenviron/mediamtx):

```bash
server/scratch/fetch_mediamtx.sh          # downloads the binary into server/vendor/
```

## Running a relay

1. **Start the RTMP server:**
   ```bash
   server/vendor/mediamtx/mediamtx server/scratch/mediamtx.yml
   ```
2. **Start MicroCaption** (live ASR, GPU): `./server/run.sh`
3. **Start the client UI:** `cd client && python3 serve.py`
4. **Point your encoder at us.** In OBS → Settings → Stream → Custom:
   - Server: `rtmp://<this-box-ip>:1935/live/stream`
   - Stream key: `stream` (or anything; the path is the key)
5. **Start the relay** in the dashboard → **Relay → YouTube** tab:
   - **Source:** `rtmp://localhost:1935/live/stream` (pre-filled from config)
   - **Destination:** your YouTube ingest URL + key,
     e.g. `rtmp://a.rtmp.youtube.com/live2/xxxx-xxxx-xxxx-xxxx`
   - **Start relay.**

Captions appear on the YouTube watch page (enable CC). Tune
`io.egress.caption_delay_ms` in `settings.yaml` so captions line up with the
picture (≈ ASR latency, default 2500 ms).

## How it works

- `server/microcaption/io/egress.py`
  - `EgressPipeline` — `uridecodebin → [video → cccombiner → x264enc] +
    [audio → AAC] → flvmux → rtmp2sink`, and taps the audio to a 16 kHz mono
    appsink for ASR (one decode, shared clock). Drop-in `InputOutputManager`.
  - `CaptionInjector` — ASR caption text → CEA-608 pairs → frame-paced
    `cc_data` via `ccconverter`, pushed from its **own pacer thread** (pushing
    into `cccombiner` from the video streaming thread dead­locks to
    `NOT_LINKED` on a live pipeline) and stamped onto the running clock by
    `appsrc do-timestamp` so captions align with the picture.
- Dispatch: `start_session(url, dest)` in `server/main.py` → a `relay` session;
  the ASR caption callback feeds `sess.injector.push_lines(...)`.

### Encoder gotchas (hard-won)
- Embedding requires **`x264enc`** (CPU); `vah264enc` can't link the caption
  pad. NVENC/CUDA stay free for Parakeet.
- `cccombiner`'s caption pad must be fed **`format=cc_data`**, *not* `cdp` —
  `x264enc` only writes the A53/`GA94` SEI from `cc_data` metas.

## Validating without YouTube

- `server/scratch/egress_loopback_test.py` — spins up mediamtx + a fake encoder,
  runs the real `EgressPipeline`, and verifies the output carries video + audio
  + `GA94` caption SEI, then decodes the CEA-608 text back. No GPU/YouTube.
- `server/scratch/egress_m3_test.py` — same against a file source.
- `server/scratch/egress_spike.py` — the original embed feasibility proof.

## SDI output with closed captions

On the dashboard's **SDI** tab, pick an input and an output. The picture goes
back out as 1080i59.94 with stereo sound, and closed captions (CEA-608 CC1 in
CEA-708 packets) on VANC line 9. It runs about 7 s behind the input so captions
line up with the speech. Without the dashboard:
```bash
curl localhost:8765/api/start --data-urlencode url=sdi://0 \
  --data-urlencode dest=sdi://1
```

- The output stops if MicroCaption or the machine stops. In a live signal path,
  put an SDI bypass switch around it.
- On a DeckLink Duo 2, each connector is an input or an output. Use two
  different numbers.
- `server/tests/test_sdi_output.py` checks the whole chain up to the card.

## Burnt-in captions (TelVue and other SRT/RTMP receivers)

The dashboard's **Burnt-in → TelVue** tab draws the captions into the picture
instead of embedding them, so they show on any receiver. Settings are under
`io.burn_in` in `settings.yaml`.

- **Source:** a DeckLink input directly (`sdi://N`), or the OBS feed through
  mediamtx as above. Only one program can open an SDI input, so close OBS's
  DeckLink source before using `sdi://N`.
- **Destination, TelVue pulls a link (simplest):** keep mediamtx running and send to
  `rtmp://localhost:1935/live/captioned`, then point the TelVue at
  `rtmp://<this-machine-ip>:1935/live/captioned`. The link only works while a
  session is running, starting about 7 s after it begins.
  For a TelVue on another network, forward TCP 1935 to this machine and run
  mediamtx with `server/scratch/mediamtx.public.yml` instead: outsiders can then
  only read that one stream.
- **Destination, SRT:** the HyperCaster listens, so add a Live Stream of type SRT
  with a port there, then use `srt://<telvue-ip>:<port>` here.
- **Destination, RTMP push:** `rtmp://<telvue-ip>/telvue-rtmp/<stream-name>`.
  The application name `telvue-rtmp` is fixed by TelVue; the HyperCaster side
  uses `127.0.0.1` with the same stream name.
- Same thing without the dashboard:
  ```bash
  curl localhost:8765/api/start --data-urlencode url=sdi://0 \
    --data-urlencode dest=srt://<telvue-ip>:<port> -d captions=burn
  ```

Caption size and placement can be changed while the feed runs. The session's
dashboard card shows the outgoing picture with the caption box on it: drag or
resize the box, set the text size, then press **Apply**. Nothing changes on air
before that. Or, with the box in % of the picture (left, top, width, height):
```bash
curl localhost:8765/api/session/<id>/caption-style -d size=22 -d x=10 -d y=60 -d w=80 -d h=20
```

The size and box you apply are remembered for the next session, in
`server/config/caption_style.json`. Delete that file to go back to
`io.burn_in` in `settings.yaml`.

A/V is held back `caption_delay_ms` (default 6.5 s) so words appear as they are
spoken. If words show late, raise it. The TelVue adds its own delay on top.

`server/scratch/burnin_loopback_test.py` checks the media path without a GPU,
SDI card or TelVue.
