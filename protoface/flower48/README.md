# Storyboard-driven PROTOFACE episode

Dispatch **Precious Flower storyboard render** on the default branch. It renders a 60-second episode as four 15-second sequences. Each sequence has twelve ordered storyboard panels, split into three five-second API calls so an approved segment can be reused.

The private production folder contains `clips.json` (12 units in numerical order, a compiled prompt and four panel records per unit), `frames/01.jpg` through `48.jpg` and `voice/01.mp3` through `12.mp3`. Each panel has its global integer ID and a positive integer display length in 24-fps frames. Each unit totals 120 frames. Use a complete five-second speaker-timed guide, including the designated voiceover for thoughts and silence for listener-only shots. Exact wording and speaker/mode cues belong in the prompt. Keep the local recipient key until delivery.

With GitHub CLI authenticated, install Python cryptography locally. Dispatch the workflow, then use its run number once the exchange artifact is available.

```bash
gh workflow run flower48.yml --repo OWNER/REPO -f parts=all -f take=1
python protoface/flower48/exchange.py send OWNER/REPO RUN_ID PRIVATE_INPUTS --keys PRIVATE_KEYS
python protoface/flower48/exchange.py collect OWNER/REPO RUN_ID PRIVATE_OUTPUTS --keys PRIVATE_KEYS
```

If the CLI cannot download from GitHub’s artifact storage, download the same artifact ZIP through your GitHub connection and pass its local path with `--artifact-zip` to either command.

The runner validates selected payloads with the live MiniMax H3 schema and sends four ordered reference images and one audio guide per unit at 480p. Render requests have stable idempotency keys. Reuse the same inputs and take number to recover an interrupted request. Keep the original artifacts and keys. Set `--attempt` for a GitHub rerun of the same run. Encrypted inputs travel on a run-specific branch. Encrypted outputs, a frame contact sheet and a technical QA record are returned per completed unit, including when another unit fails.

Review the native picture against each numbered panel. Check the speaker, silent listener, thought voice, hands and object contact, wardrobe, screen direction, expression, and continuing object state. Frame differences flag possible freezes and cuts. They cannot verify anatomy, language or emotional correctness. Listen to the isolated dialogue. Prefer trimming, reframing, accurate subtitles, a clean dialogue mix and sound retiming before ordering another take. For a defective generation choose only those unit numbers, e.g. `-f parts=3,7 -f take=2`. Preserve accepted units, check both sides of each join, and review the final assembly with the locked voices, score and effects.


Each encrypted result includes the native video and a visual contact sheet. The review also compares the original panel with early, middle and late frames of its intended on-screen duration. The QA JSON records the camera and action instruction, overlapping speaker or thought cues, picture-change metrics, a local Mandarin transcription, text similarity and words outside the intended cue window. A model download or diagnostic failure is flagged for manual review and the paid video is preserved. Singapore particles, names and homophones can cause false transcription flags. Check character identity, the actual visible speaker and silent lips by watching the picture and listening to the locked mix.

### Finish the reviewed episode

The editor runs locally and makes zero provider calls. Install FFmpeg with libass, a CJK font matching the caption file, Python 3.10+, NumPy and OpenCV. Put collected outputs in `sources/take-N/NN/native.mp4`. Inside the private production pack, `edit.json` selects each panel's source unit, take, first native frame, exclusive stop frame, and optional interpolated crop as `[x, y, width]` in source pixels. A null crop uses the full picture. The original panel durations determine the exact cut timing.

```bash
python protoface/flower48/finish.py --clips clips.json --edit edit.json \
  --sources sources --audio master.flac --subs captions.ass --output episode.mp4
```

The editor preserves animation across adjacent frames, burns speaker-labelled captions, uses the complete approved stereo mix, fades the ending, and verifies the 1,440-frame picture and 60-second audio before replacing the deliverable. Fix a local framing or audio issue and run this command again without dispatching the paid workflow.

A panel can include an optional `artwork_track` path relative to `edit.json` for local animation corrections. The JSON track maps zero-based panel frame numbers to `[x, y, "patch.png"]`. Each patch is an 8-bit RGBA drawing relative to the track file. The editor composites it at the specified position in the 854 × 480 picture before applying effects and captions. Keep these drawings with the private production files.
