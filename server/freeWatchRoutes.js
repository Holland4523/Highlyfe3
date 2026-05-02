'use strict';

const express = require('express');
const multer = require('multer');
const path = require('path');
const fs = require('fs');
const { execFile } = require('child_process');
const { nanoid } = require('nanoid');

const router = express.Router();

// ─── Config ──────────────────────────────────────────────────────────────────
const WATCH_MAX_SECONDS    = parseInt(process.env.WATCH_MAX_SECONDS     || '20');
const WATCH_FRAME_COUNT    = parseInt(process.env.WATCH_FRAME_COUNT     || '8');
const WATCH_MAX_BATCH      = parseInt(process.env.WATCH_MAX_BATCH_VIDEOS || '4');
const WATCH_UPLOAD_MAX_MB  = parseInt(process.env.WATCH_UPLOAD_MAX_MB   || '500');

const PUBLIC_DIR        = path.join(__dirname, '..', 'public');
const UPLOAD_DIR        = path.join(PUBLIC_DIR, 'uploads');
const CONTACT_DIR       = path.join(PUBLIC_DIR, 'contact_sheets');
const FREE_WATCH_SCRIPT = path.join(__dirname, '..', 'scripts', 'free_watch.py');
const PYTHON            = process.platform === 'win32' ? 'python' : 'python3';

[UPLOAD_DIR, CONTACT_DIR].forEach(d => fs.mkdirSync(d, { recursive: true }));

// ─── Multer ───────────────────────────────────────────────────────────────────
const storage = multer.diskStorage({
  destination: (req, file, cb) => cb(null, UPLOAD_DIR),
  filename:    (req, file, cb) => {
    const ext = path.extname(file.originalname).toLowerCase();
    cb(null, `${nanoid()}_${Date.now()}${ext}`);
  },
});

const ALLOWED_EXTS  = new Set(['.mp4', '.mov', '.m4v', '.webm']);
const ALLOWED_MIMES = new Set(['video/mp4', 'video/quicktime', 'video/x-m4v', 'video/webm']);

const fileFilter = (req, file, cb) => {
  const ext = path.extname(file.originalname).toLowerCase();
  if (ALLOWED_MIMES.has(file.mimetype) || ALLOWED_EXTS.has(ext)) {
    cb(null, true);
  } else {
    cb(new Error(`Unsupported type: ${file.mimetype} (${ext})`), false);
  }
};

const upload = multer({
  storage,
  fileFilter,
  limits: { fileSize: WATCH_UPLOAD_MAX_MB * 1024 * 1024 },
});

// ─── Helpers ──────────────────────────────────────────────────────────────────
function runAnalyzer(source, outputDir, opts = {}) {
  return new Promise((resolve, reject) => {
    const args = [
      FREE_WATCH_SCRIPT,
      source,
      outputDir,
      '--max-seconds', String(opts.maxSeconds || WATCH_MAX_SECONDS),
      '--frames',      String(opts.frames     || WATCH_FRAME_COUNT),
    ];
    if (opts.productName)  args.push('--product-name',  opts.productName);
    if (opts.manualNotes)  args.push('--manual-notes',  opts.manualNotes);

    execFile(PYTHON, args, { maxBuffer: 20 * 1024 * 1024 }, (err, stdout, stderr) => {
      if (err && !stdout) return reject(new Error(stderr || err.message));
      try {
        const result = JSON.parse(stdout);
        if (result.error) return reject(new Error(result.error));
        resolve(result);
      } catch {
        reject(new Error(`Analyzer returned invalid JSON: ${stdout.slice(0, 200)}`));
      }
    });
  });
}

function copyContactSheet(srcPath, sessionId) {
  const dest = path.join(CONTACT_DIR, `${sessionId}.jpg`);
  fs.copyFileSync(srcPath, dest);
  return `/contact_sheets/${sessionId}.jpg`;
}

function cleanupFile(filePath) {
  try { fs.unlinkSync(filePath); } catch {}
}

function parseOpts(body) {
  return {
    productName: (body.productName || '').trim(),
    maxSeconds:  parseInt(body.maxSeconds  || WATCH_MAX_SECONDS),
    frames:      parseInt(body.frames      || WATCH_FRAME_COUNT),
    manualNotes: (body.manualNotes || '').trim(),
  };
}

// ─── Routes ───────────────────────────────────────────────────────────────────

router.get('/health', (req, res) => {
  res.json({ status: 'ok', service: 'free-watch' });
});

// URL-based analysis (yt-dlp download → frames → contact sheet)
router.post('/url-analyze', express.json(), async (req, res) => {
  const { url } = req.body || {};
  if (!url || typeof url !== 'string' || !url.startsWith('http')) {
    return res.status(400).json({ error: 'Provide a valid video URL in the request body' });
  }

  const sessionId = nanoid();
  const outputDir = path.join(UPLOAD_DIR, sessionId);
  fs.mkdirSync(outputDir, { recursive: true });

  try {
    const opts = parseOpts(req.body);
    const result = await runAnalyzer(url, outputDir, opts);
    const sheetUrl = copyContactSheet(result.contact_sheet_path, sessionId);

    res.json({
      sessionId,
      frames_extracted:  result.frames_extracted,
      duration_seconds:  result.duration_seconds,
      resolution:        result.resolution,
      video_info:        result.video_info || {},
      contact_sheet_url: sheetUrl,
      generated:         result.generated,
      combined: {
        generated: result.generated,
        actual_video_evidence: {
          total_frames_extracted: result.frames_extracted,
          contact_sheet_urls:     [sheetUrl],
        },
      },
    });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

// Single file upload analysis
router.post('/upload-analyze', upload.single('video'), async (req, res) => {
  if (!req.file) return res.status(400).json({ error: 'No video file uploaded (field: video)' });

  const sessionId = nanoid();
  const outputDir = path.join(UPLOAD_DIR, sessionId);
  fs.mkdirSync(outputDir, { recursive: true });

  try {
    const opts = parseOpts(req.body);
    const result = await runAnalyzer(req.file.path, outputDir, opts);
    const sheetUrl = copyContactSheet(result.contact_sheet_path, sessionId);

    res.json({
      sessionId,
      frames_extracted:  result.frames_extracted,
      duration_seconds:  result.duration_seconds,
      resolution:        result.resolution,
      contact_sheet_url: sheetUrl,
      generated:         result.generated,
      combined: {
        generated: result.generated,
        actual_video_evidence: {
          total_frames_extracted: result.frames_extracted,
          contact_sheet_urls:     [sheetUrl],
        },
      },
    });
  } catch (err) {
    res.status(500).json({ error: err.message });
  } finally {
    cleanupFile(req.file.path);
  }
});

// Batch file upload analysis (up to WATCH_MAX_BATCH videos)
router.post('/upload-batch', upload.array('videos', WATCH_MAX_BATCH), async (req, res) => {
  if (!req.files || req.files.length === 0) {
    return res.status(400).json({ error: 'No video files uploaded (field: videos)' });
  }

  const sessionId       = nanoid();
  const results         = [];
  const contactSheetUrls = [];
  let   totalFrames     = 0;
  const combined        = { fidelity_notes: '', sora_prompt: '' };

  for (let i = 0; i < req.files.length; i++) {
    const file       = req.files[i];
    const vidId      = `${sessionId}_v${i}`;
    const outputDir  = path.join(UPLOAD_DIR, vidId);
    fs.mkdirSync(outputDir, { recursive: true });

    try {
      const opts   = parseOpts(req.body);
      const result = await runAnalyzer(file.path, outputDir, opts);
      const url    = copyContactSheet(result.contact_sheet_path, vidId);

      contactSheetUrls.push(url);
      totalFrames += result.frames_extracted;

      if (i === 0) {
        combined.fidelity_notes = result.generated.fidelity_notes;
        combined.sora_prompt    = result.generated.sora_prompt;
      } else {
        combined.fidelity_notes += ` | Ref ${i + 1}: ${result.generated.fidelity_notes}`;
      }

      results.push({
        file:             file.originalname,
        frames_extracted: result.frames_extracted,
        duration_seconds: result.duration_seconds,
        contact_sheet_url: url,
        generated:        result.generated,
      });
    } catch (err) {
      results.push({ file: file.originalname, error: err.message });
    } finally {
      cleanupFile(file.path);
    }
  }

  if (totalFrames < 2) {
    return res.status(422).json({
      error: `Only ${totalFrames} total frame(s) extracted across all videos — need at least 2`,
    });
  }

  res.json({
    sessionId,
    videos_processed: results.filter(r => !r.error).length,
    results,
    combined: {
      generated: combined,
      actual_video_evidence: {
        total_frames_extracted: totalFrames,
        contact_sheet_urls:     contactSheetUrls,
      },
    },
  });
});

module.exports = router;
