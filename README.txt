Highlight Clipper
=================

Marks highlights in a long video at high speed and exports one highlight reel
with transitions and an optional music track. Everything runs on this PC. The
video never uploads anywhere.

Easiest way to run it (Windows)
  1. Open the repo's Releases page and download HighlightClipper.exe from the
     newest build. It contains Python and ffmpeg; there is nothing to install.
  2. Double click it. The app opens in your browser at http://127.0.0.1:8765
     The first launch takes a few seconds while it unpacks.
  3. Windows may show "Windows protected your PC" because the exe is not code
     signed. Click More info, then Run anyway.
  4. Click Quit (top right) when done. If you just close the tab, it stops on its
     own about 3 minutes later. Double clicking it again while it runs just
     reopens the page. You can also drag a video file onto the exe.
  A new exe is built automatically by GitHub Actions on every push to main.

Running from source instead
  One time setup (Windows 10/11, in a terminal)
  winget install Python.Python.3.12
  winget install Gyan.FFmpeg
Close the terminal afterward so new windows pick up the PATH changes.
Alternative to the ffmpeg install: put ffmpeg.exe and ffprobe.exe in this folder.

Start
  Double click "Start Highlight Clipper.bat", or drag a video file onto it.
  The app opens in your browser at http://127.0.0.1:8765
  Keep the black console window open while you work. Close it to stop.

LiveBarn downloads
  LiveBarn downloads come in 30 minute blocks, so one game is 2 or 3 files.
  Click Join segments, select all the blocks for the game, check the order,
  then Join and open. The join copies the video without re-encoding, so it is
  fast and keeps full quality. The joined file saves next to the first block as
  <name>_joined.mp4. It needs free disk space equal to the blocks' total size.
  After a join, the joined video opens with purple dashed lines on the timeline
  at each seam. Press R (or Review all seams) to play 5 s before and 5 s after
  every seam at 1x. "Join point" flashes where the files meet. If the game
  jumps or repeats there, the blocks were out of order. Click Reorder and rejoin
  on the seam bar: the join list reopens with this video's blocks in their
  current order. Seam N sits between blocks N and N+1. Move blocks with the
  arrows and click Rejoin and open. With "Replace the old joined file" ticked,
  the bad join is deleted after the new one is made, and any highlights you
  already marked move with their blocks, and the crop, music and export
  settings carry over. Highlights in a block you removed are dropped.

Workflow
  1. Open a video (Open video button, paste a path, or drag onto the .bat).
  2. Play at 4x to 16x. Press M at each moment you want.
     Each mark lands at playhead minus (reaction time x speed).
  3. Review: arrow up/down selects a highlight, P previews it at 1x,
     [ ] change seconds before, ; ' change seconds after, , . move the mark.
  4. Pick transition, music track and volumes, then Export.
  5. The reel saves next to the source video as <name>_highlights_<date>_<time>.mp4

Crop
  One crop applies to the whole project. The player always shows the full
  frame with the crop box on top; everything outside the box is dimmed and does
  not export. Click Crop under the video to put a box on it, then drag the white
  corners or edges to size it, and drag inside the box to move it. The dropdown
  next to Crop locks the shape (16:9, 4:3, 1:1, 4:5, 9:16) or leaves it Free.
  Z turns the crop off and on. Remove crop clears it.
  The crop exports at its real pixel size with no upscaling: a 9:16 crop of a
  1280x720 video exports at 404x720. The badge at the bottom right shows the
  export size. The crop saves with the marks.

View zoom
  Scroll on the video to zoom the player in for a closer look (up to 4x), and
  drag outside the crop box to pan. = and - zoom from the center, 0 resets.
  View zoom only changes what you see; it never changes the export. It looks
  grainy at high zoom because it enlarges the same source pixels.

Text on the video
  Select a clip and press T (or + Add text on its card). Type the text; Enter
  starts a new line, Escape finishes. If the playhead is inside the clip, the
  text starts there; otherwise it runs from the clip start. It runs to the clip
  end unless you set "to". Shows from/to are seconds into the clip; blank means
  the clip's start or end. From here and To here use the playhead.
  Drag the text on the video to place it, or use Top, Middle, Bottom. Sizes S,
  M, L, XL scale with the export size, so they look the same at any crop. Pick
  Outline (white text, dark edge) or Box (dark box behind it) and a color.
  Text fades in and out over 0.25 s unless it starts or ends with the clip.
  A clip can hold several texts. Text belongs to its clip: it moves with the
  mark, stays inside the clip's before and after window, and goes away if the
  clip is excluded or deleted. A yellow bar in the zoom strip shows when each
  text is on screen. When paused, the selected text shows faintly even outside
  its time, so you can always place it.

Title screen
  Open Title screen on the right. Type a title and an optional subtitle (date,
  score). It shows at the start of the reel for the set seconds, then uses the
  reel's transition into the first clip. Background is black, or a blurred and
  darkened frame from the video: move the playhead to a good frame and click
  Use frame here. Preview title shows it on the player; Play all starts with
  it; click it to skip. The title saves with the marks for that video.

Reviewing the reel
  Zoom strip (below the video): shows about 60 s around the playhead so clips
  are readable on a full game. Mouse wheel zooms. Drag a clip's edge to trim it.
  Whole video bar (thin, below that): the progress bar. Click or drag to seek;
  hover to see the time.
  Play button on a clip, or P: plays that clip at 1x.
  Play all, or A: plays every clip back to back, instantly. Transitions are
  approximated with a quick dip to black.
  Render preview: makes a fast 540p version with the real transitions, fades
  and music, then plays it in a popup. Export makes the full quality file.

Keys
  Space or K   play, pause            J / L        slower, faster
  1 2 3 4 5    1x 2x 4x 8x 16x        M            mark highlight
  Left/Right   5 s (Shift: 1 s)       Up/Down      select highlight
  P            play selected clip     X            include, exclude
  A            play all clips         R            review seams
  [ ]          before -/+ 0.5 s       ; '          after -/+ 0.5 s
  , .          move mark -/+ 0.5 s    Del          delete (Ctrl+Z undo)
  Z            crop on, off           = - 0        view zoom in, out, reset
  T            add text to the selected clip

Files
  Marks autosave to <video>.highlights.json next to the video, so you can close
  the app and pick up later. Delete that file to start over.

Notes
  If playback stalls, the app nudges it forward after 2.5 s. "Buffering..." or
  the exact playback error shows in the bottom left of the video. HEVC files
  play only if your graphics card can decode HEVC; LiveBarn files are H.264.
  Chrome mutes audio above 4x. That is a browser limit.
  Export re-encodes each clip (frame accurate), then joins them. Expect roughly
  1 to 3 minutes for a 3 to 5 minute reel at 1080p on a recent desktop CPU.
  Music loops if shorter than the reel and fades out over the last 2 s.
