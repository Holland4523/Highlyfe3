'use strict';

const express = require('express');
const cors    = require('cors');
const path    = require('path');

const app = express();

app.use(cors());
app.use(express.json({ limit: '10mb' }));
app.use(express.urlencoded({ extended: true }));

// ─── Free-watch video analysis routes ────────────────────────────────────────
const freeWatchRoutes = require('./server/freeWatchRoutes');
app.use('/api/free-watch', freeWatchRoutes);

// ─── Static files ─────────────────────────────────────────────────────────────
app.use(express.static(path.join(__dirname, 'public')));

// ─── Sora / video generation stub ─────────────────────────────────────────────
// Replace this handler with your actual Sora API integration from Replit.
const multer = require('multer');
const genUpload = multer({ dest: path.join(__dirname, 'public', 'uploads') });

app.post('/api/generate', genUpload.single('productPhoto'), (req, res) => {
  // TODO: plug in your Sora API key and generation logic here
  res.status(501).json({
    error: 'Generation not yet connected — paste your Sora API integration here in server.js /api/generate',
    prompt: req.body?.prompt || '',
  });
});

// ─── SPA fallback ─────────────────────────────────────────────────────────────
app.get('*', (req, res) => {
  res.sendFile(path.join(__dirname, 'public', 'index.html'));
});

const PORT = process.env.PORT || 3000;
app.listen(PORT, () => {
  console.log(`Highlyfe Video Studio → http://localhost:${PORT}`);
});
