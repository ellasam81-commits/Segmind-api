# Storyboard-driven PROTOFACE episode

Dispatch **Precious Flower storyboard render** on the default branch. It renders a 60-second episode as four 15-second sequences. Each sequence has twelve ordered storyboard panels, split into three five-second API calls so an approved segment can be reused.

The private production folder contains `clips.json` (12 units in numerical order, a compiled prompt and four panel records per unit), `frames/01.jpg` through `48.jpg` and `voice/01.mp3` through `12.mp3`. Each panel has its global integer ID and a positive integer display length in 24-fps frames. Each unit totals 120 frames. Use a complete five-second speaker-timed guide, including silence during thought and listener reactions where appropriate. Exact wording and speaker/mode cues belong in the prompt. Keep the local recipient key until delivery.

With GitHub CLI authenticated, install Python cryptography locally. Dispatch the workflow, then use its run number once the exchange artifact is available.

```bash
gh workflow run flower48.yml --repo OWNER/REPO -f parts=all -f take=1
python protoface/flower48/exchange.py send OWNER/REPO RUN_ID PRIVATE_INPUTS --keys PRIVATE_KEYS
python protoface/flower48/exchange.py collect OWNER/REPO RUN_ID PRIVATE_OUTPUTS --keys PRIVATE_KEYS
```

If the CLI cannot download from GitHub’s artifact storage, download the same artifact ZIP through your GitHub connection and pass its local path with `--artifact-zip` to either command.

The runner validates selected payloads with the live MiniMax H3 schema and sends four ordered reference images and one audio guide per unit at 480p. Render requests have stable idempotency keys. Reuse the same inputs and take number to recover an interrupted request. Keep the original artifacts and keys. Set `--attempt` for a GitHub rerun of the same run. Encrypted inputs travel on a run-specific branch. Encrypted outputs, a frame contact sheet and a technical QA record are returned per completed unit, including when another unit fails.

Review the native picture against each numbered panel. Check the speaker, silent listener, thought voice, hands and object contact, wardrobe, screen direction, expression, and continuing object state. Frame differences flag possible freezes and cuts. They cannot verify anatomy, language or emotional correctness. Listen to the isolated dialogue. Prefer trimming, reframing, accurate subtitles, a clean dialogue mix and sound retiming before ordering another take. For a defective generation choose only those unit numbers, e.g. `-f parts=3,7 -f take=2`. Preserve accepted units, check both sides of each join, and review the final assembly with the locked voices, score and effects.
