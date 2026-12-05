# Loop

A stripped-down movie player for day-to-day animation review.
Python + PySide6 (UI, plain light classic-style look) + PyAV (FFmpeg decoding). No mpv / libmpv needed.

## Setup

```
pip install -r requirements.txt
```

That's all for playback: PyAV ships its own FFmpeg libraries, and audio uses Qt's
built-in `QtMultimedia` (part of PySide6). ffmpeg on PATH is only needed by yt-dlp
for merging downloaded video+audio streams (`brew install ffmpeg` / `apt install ffmpeg`
/ ffmpeg.exe on PATH).

Run:

```
python main.py                    # empty
python main.py shot010.mov        # open a movie
python main.py review.json        # open a session
```

## Shortcuts

| Key | Action |
|---|---|
| Space | Play / pause |
| Left / Right | Step 1 frame (Shift = 10 frames; mouse wheel on timeline also steps). Continues into the next / previous clip at a clip's in / out; stops only at the head / tail of the sequence. While a clip's local in/out timeline is open, stepping covers the whole file so trims can be adjusted |
| Left-drag on the movie | Scrub through the whole sequence |
| Double-click a clip bar | Show / hide that clip's local in/out timeline (Esc also hides) |
| Ctrl+drag a clip bar | Reorder clips |
| Home / End | Go to clip in / out |
| Up / Down | Previous / next clip |
| I / O | Set the play range start / end at the current frame. Only while the mouse is over a visible local in/out timeline: set the clip's in / out instead |
| Alt+X | Clear the play range. Only while the mouse is over a visible local in/out timeline: clear the clip's in/out instead |
| Ctrl+Up / Ctrl+Down | Expand / shrink the play range by one clip on each side (shrinking stops at the current clip) |
| Ctrl+Shift+Up / Ctrl+Shift+Down | Expand / shrink the play range by 0.5 s on each side (frame snapped; collapses to "no range" once it covers everything) |
| Ctrl+Right / Ctrl+Left | Set the play range to the current clip; press again to move on to the next / previous clip |
| Drag the blue triangle caps on a clip's own timeline | Move that clip's in / out point (the caps are always visible, at the ends of the bar while nothing is set) |
| Drag a clip bar's left / right edge | Move that clip's in / out point (global timeline) |
| Drag the orange triangle caps on the global timeline | Move the play range start / end. The caps are always visible, at the two ends of the bar while no range is set; dragging one back to its end reopens that side |
| M | Mute |
| Delete | Remove clip from session |
| Ctrl+O / Ctrl+Shift+A | Open movie (new session) / add movies |
| Ctrl+S / Ctrl+Shift+S / Ctrl+Shift+O | Save / Save as / Open session |
| Ctrl+D | Download from URL (yt-dlp) |
| Ctrl+E | Export as movie (flat H.264 / AAC .mp4) |

The current time is shown by the box on the red playhead of the timelines (there is no readout in the toolbar).
The global timeline's grid is described under *Frame grid and markers*.

Drag movie files onto the window to add them; drag a `.json` to open a session.
Ctrl+drag clip bars in the global timeline to reorder the edit.

## Session format

Movies are never embedded; the session stores paths only (absolute, plus relative
to the session file as a fallback so folders can be moved). `in` is the first
included frame and `out` the last included frame, in seconds.

```json
{
  "loop_session": 3,
  "play_range": [0.5, 4.0],
  "current": 0,
  "clips": [
    {"path": "/shots/sh010_v003.mov", "relpath": "../shots/sh010_v003.mov",
     "in": 0.5, "out": 3.25, "duration": 5.0, "fps": 24.0}
  ]
}
```

## yt-dlp

Ctrl+D opens the downloader. Finished files are added to the session and played.
"Update yt-dlp" runs `pip install -U yt-dlp` (or `yt-dlp -U` if you use a standalone binary).

## Sequence timeline & gapless playback

The strip under the transport bar shows every clip in the session end to end, like a
track in an editing app. Block width is the clip's *trimmed* length (in..out), the
the red playhead moves across the whole sequence (clips are not highlighted while playing). Click
or drag anywhere to scrub through the entire sequence; scrubbing crosses clip
boundaries, and if you were playing, playback resumes where you let go. The mouse
wheel over it steps frames. (The thin timeline above the buttons is still the
in/out editor for the current clip.) Only the global timeline is shown by default. Double-click a clip bar to open the per-clip
timeline above the transport bar, where you set that clip's in/out (I / O or Alt+X while the mouse is over it; elsewhere those keys drive the play range); double-click
the same bar again (or press Esc) to hide it. Playback always loops: clips play one
after another in timeline order and wrap back to the beginning.

**Play range.** Press `I` to set the range start and `O` to set the range end at the current
frame (the end line sits after the current frame, so that frame is included). The two yellow
lines on the global timeline mark the range, the rest is dimmed, and playback loops over that
region only, across clip boundaries. Alt+X clears it. The range is saved in the session as
`play_range` (global seconds), so it follows the timeline if clips are trimmed or reordered
before it.

If the next clip is not ready within a second (huge frames, slow disk), playback falls back to a normal load of that clip instead of stalling, so the sequence always runs through to the end and wraps.

The next clip is opened and its first frames are decoded
while the current one is still playing, then switched in on the exact frame boundary, so
cuts show no black frame or pause. Audio continues across the cut as well. Mixed frame
rates work (each clip plays at its own rate). If a following clip is ever too slow to
open, the last frame stays on screen until it is ready instead of going black.
Clip lengths for the strip are read from the file headers in the background, so a
freshly dropped clip appears as a hatched block for a moment before it gets its true width.

## Frame grid and markers

**Both timelines** use the same layout and height: a thin strip on top (the current-time box, and on the
global timeline the grid legend), the clip bar (the global bar shows just the clip names, with the major grid lines drawn across it so a length can be
measured by counting them), and below
the bar the grid ticks and time labels, so nothing is drawn over the clips. The red playhead line carries a
box with the current frame: the sequence frame on the global timeline, the clip's own frame on the local one.

**Global timeline.** One grid, in sequence time. Only a fixed ladder of spacings is ever used, so the
gap always means something round, and the pair in use is printed above the bar at the right (for
example `grid: major 5s · minor 1s`; it moves to the left when the playhead is at the right end):

| major (labeled, tall tick) | minor (short tick) | lines per major |
|---|---|---|
| 0.5 s | 0.1 s | 5 |
| 1 s | 0.2 s | 5 |
| 2 s | 0.5 s | 4 |
| 5 s | 1 s | 5 |
| 10 s | 2 s | 5 |
| 15 s / 30 s | 5 s | 3 / 6 |
| 1 min | 10 s | 6 |
| 2 min / 5 min | 30 s / 1 min | 4 / 5 |
| 10 min, 30 min, 1 h | 2 min, 5 min, 10 min | 5, 6, 6 |

The smallest row whose major spacing is at least 90 px is used, so lines are never denser than about
18 px apart and never sparser than one labeled line per ~225 px. Lines do not depend on the clips'
frame rates. When the view is zoomed in so far that one frame is at least 8 px wide, a tiny tick for
every single frame is added (per clip, at its own frame rate); `FRAME_TICK_PX` and the ladder
(`TIME_LADDER`) are in `sequence_timeline.py` / `gridutil.py`.

**Local (clip) timeline.** Draws a tick for every frame, stepping up to round intervals when ticks
would be closer than 5 px (`MIN_TICK_PX` in `gridutil.py`). It always shows its in / out markers, at the
clip ends when nothing is set, so they can be dragged straight away.

## Export as movie

File > Export as Movie (Ctrl+E) bakes the session into one flat `.mp4` (H.264 High, yuv420p, BT.709, CRF 18;
AAC 192 kbit/s stereo when any clip has sound). Clips are exported in order with their in / out trims.
If a play range is set you are asked whether to export only the range or the entire session.
The output uses the first clip's frame size and frame rate; clips of another size are letterboxed
(pixel aspect respected) and clips of another frame rate are repeated / dropped by time. Clips without
audio contribute silence so sound stays in sync. A progress dialog with Cancel is shown; a cancelled or failed export leaves
no partial file. Needs a PyAV build with `libx264` (the standard pip wheels have it).

## Cursors

Hovering something draggable changes the cursor to say what it will move: a `[` bracket
labelled **IN** (head of a clip), a `]` bracket labelled **OUT** (tail of a clip), and yellow
flags labelled **START** / **END** for the play range.

## Scrubbing

Scrubbing is built to stay responsive however fast you drag:

* Only the newest mouse position matters. Older targets are dropped, and a decode in progress is abandoned as soon as a newer one arrives.
* While dragging, just the target frame is decoded (no stepping preroll); the preroll is filled in the moment you let go.
* If the exact frame is not decoded yet, the closest cached frame is shown meanwhile and replaced as soon as the real one is ready.
* Dragging across clips never queues up file opens: while a clip is opening, the target just updates and the newest one is applied when the open finishes. Audio decoding for clips opened mid-drag is postponed until you stop or press play.
* **Scrub proxies.** As soon as clips are in the session, a background thread decodes a set of small (320 px wide) frames, evenly spread over each clip (up to 160 per clip, fewer when the session has many clips). While you drag, the proxy frame nearest to the target is painted immediately, even in a clip that has not been opened yet, and is swapped for the full-resolution frame the moment it is decoded. This is what keeps the picture following the mouse when you cross from one clip to another, or jump around inside a long-GOP file. Proxy building pauses during playback, and is rebuilt if a movie file changes on disk.
* **Warm clips.** A clip you leave is not closed: its decoder, open file and already-decoded frames stay available (the last 4 clips, 192 MiB of frames each), so scrubbing back into it shows exact frames instantly. If the file was re-rendered in the meantime, it is re-opened instead. Clips you merely scrub through do not start decoding their audio until you land on them.

## Frames / seconds toggle (last toolbar button)

The `fr` / `sec` button switches everything on both timelines that shows a time between frames and seconds
(the choice is remembered): the labels under the grid, the global timeline's grid legend and the box on the
red playhead (a frame number, or seconds with two decimals).

The grid lines themselves are always on round seconds (see the ladder above), whichever unit is shown; the
unit only changes what is written on them. In **frames mode** every labeled line carries the true frame number
at that point. On the **local** timeline that is time x the clip's own frame rate. On the **global** timeline it is
the sequence frame count with every clip counted at its own frame rate, so with mixed frame rates the numbers
are not round or evenly spaced (for example 0, 125, 250, 390 ...) but each one is the real frame there. The
legend above the global timeline always states the line spacing in seconds. The local timeline shows the clip's
frame rate above it, at the right (`30 fps`).

In both timelines the labeled (major) grid lines run the full height of the footer in near-black, with the
label to their right, and the minor ticks are short and grey, so the two are easy to tell apart. The start / end caps are triangles whose tip points outwards (left of the start line, right of the end line).

## Playback mode (the button after "next clip")

One button cycles through three modes; the choice is remembered between runs. The default is Loop.

| Icon | Mode | At the end of the sequence (or play range) |
|---|---|---|
| arrow into a wall | Play once | Stops on the last frame. Pressing Play there starts again from the first clip. |
| circular arrow | Loop | Wraps round to the first clip, gaplessly. |
| double arrow | Ping-pong | Plays backwards through the sequence to its start, then forwards again, and so on. |

Backwards playback decodes small blocks of frames below the playhead (it seeks to the keyframe before
each block and decodes forward), so it is as fast as that codec's seeking: intra-only and short-GOP
files are smooth; very long GOPs at high resolution may drop frames going backwards. Crossing from
one clip back into the previous one is gapless (the previous clip is prepared while you play backwards).
There is no sound while playing backwards. Pausing in the middle of a backwards run and pressing Play
continues backwards; switching to another mode while playing backwards pauses it. The turn-around
frames are not doubled.

## Starting playback without a stall

Pressing Play right after landing on a frame used to be able to freeze the picture for a moment and then
jump ahead. The cause: the clock started as soon as the frame on screen existed, while the decoder still had
to get to the frames after it (long-GOP files must be decoded from the previous keyframe), so the picture
had to catch up with the clock. Now:

* the clock starts only once the next few frames after the current one are decoded (`PLAY_BUFFER`, with a
  2 s safety timeout), so the picture never leaps;
* whenever you land on a frame, the decoder uses its idle time to read on (about a second of frames, within
  `PREFETCH_BYTES`) and to park itself right behind that frame, so Play finds the following frames ready;
* the decoder keeps an index of the file's keyframes (read from the packet headers on a background thread,
  without decoding) and uses it to carry on decoding from where it stopped, instead of seeking back and
  decoding a whole group of pictures again. An aborted decode (you pressed Space or kept dragging) is
  resumed, not restarted, and a seek that targets a keyframe itself no longer lands one group too early.

If you press Space within a fraction of a second of landing, the exact frame may still be being decoded; the
player then waits for it (the proxy picture stays up) and starts from the right frame without jumping.

## How playback works

Loop decodes with PyAV on a worker thread and paints with plain Qt, so there is no
native player dependency.

* Everything is addressed by **frame number**, so stepping, scrubbing, in/out points
  and loops are frame exact (a random-access seek returns exactly the same pixels as
  a sequential decode).
* Decoded frames live in an LRU cache (default 1 GiB for the current clip plus up to
  256 MiB for the preloaded next clip; set `LOOP_CACHE_MB` to change the first).
  Scrub caches have their own settings (environment variables): `LOOP_WARM_CLIPS` (clips kept
  open after leaving them, default 4, 0 = off), `LOOP_WARM_MB` (frame cache per such clip,
  default 192), `LOOP_PROXY_MB` (memory for scrub proxies, default 384, 0 = off) and
  `LOOP_PROXY_WIDTH` (proxy frame width, default 320).
  Short review loops end up fully cached, so looping is seamless and costs no decoding.
* Stepping backwards / scrubbing seeks to the previous keyframe and caches the frames
  leading up to the target, so the next backward steps are instant. Intra-frame codecs
  (ProRes, DNxHR, MJPEG) scrub best; a cold seek into a long-GOP H.264/H.265 file has to
  decode from its keyframe (a few hundred ms for 1080p with a 250-frame GOP).
* Audio is decoded in the background and kept in sync with the picture, including
  across loops and seeks. It is muted at speeds other than 1x. Set `LOOP_NO_AUDIO=1`
  to disable audio output entirely (e.g. on a machine without a sound device).
  All audio-device work (creating/starting the output, writing samples, volume) runs on a
  dedicated audio thread, so a slow sound device (Bluetooth, USB DAC waking up, first use of
  the multimedia backend) can never delay the picture or the time bar: playback starts at
  once and the sound joins in, at the right position, as soon as the device is ready. Set
  `LOOP_AUDIO_DEBUG=1` to print the audio-device timings to the console.
* Decoding is software (multi-threaded FFmpeg). Hardware decode is not used.
* YUV to RGB conversion uses BT.709 for HD and BT.601 for SD when the file does not
  say which. Playback speed is paced by the clip's average frame rate.

## Dark / light theme

View > Dark Theme (Ctrl+Shift+D) switches the whole UI between the light and the dark theme; the choice is remembered
between runs. Colors are defined in `theme.py` (the application palette, and the colors of the hand-painted
timelines and icons), so adjusting either theme is a matter of editing the `LIGHT` / `DARK` tables there.
The menu bar takes the window background color of the active theme, so it blends into the UI.
