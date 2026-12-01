/** Zero-dependency pure-JS EAN-13 / EAN-8 / UPC-A photo barcode decoder with Web Worker offload. */

const L_RUNS_FLAT = new Uint8Array([
  3, 2, 1, 1, // 0
  2, 2, 2, 1, // 1
  2, 1, 2, 2, // 2
  1, 4, 1, 1, // 3
  1, 1, 3, 2, // 4
  1, 2, 3, 1, // 5
  1, 1, 1, 4, // 6
  1, 3, 1, 2, // 7
  1, 2, 1, 3, // 8
  3, 1, 1, 2, // 9
]);

const G_RUNS_FLAT = new Uint8Array([
  1, 1, 2, 3, // 0
  1, 2, 2, 2, // 1
  2, 2, 1, 2, // 2
  1, 1, 4, 1, // 3
  2, 3, 1, 1, // 4
  1, 3, 2, 1, // 5
  4, 1, 1, 1, // 6
  2, 1, 3, 1, // 7
  3, 1, 2, 1, // 8
  2, 1, 1, 3, // 9
]);

// R-code run proportions match L-code run proportions (just bar/space inverted).
const R_RUNS_FLAT = L_RUNS_FLAT;

// 6-bit parity bitmask (L = 0, G = 1, MSB = first left digit) -> EAN-13 leading digit.
const PARITY_MASK_TO_FIRST_DIGIT = new Int8Array(64).fill(-1);
PARITY_MASK_TO_FIRST_DIGIT[0b000000] = 0; // LLLLLL
PARITY_MASK_TO_FIRST_DIGIT[0b001011] = 1; // LLGLGG
PARITY_MASK_TO_FIRST_DIGIT[0b001101] = 2; // LLGGLG
PARITY_MASK_TO_FIRST_DIGIT[0b001110] = 3; // LLGGGL
PARITY_MASK_TO_FIRST_DIGIT[0b010011] = 4; // LGLLGG
PARITY_MASK_TO_FIRST_DIGIT[0b011001] = 5; // LGGLLG
PARITY_MASK_TO_FIRST_DIGIT[0b011100] = 6; // LGGGLL
PARITY_MASK_TO_FIRST_DIGIT[0b010101] = 7; // LGLGLG
PARITY_MASK_TO_FIRST_DIGIT[0b010110] = 8; // LGLGGL
PARITY_MASK_TO_FIRST_DIGIT[0b011010] = 9; // LGGLGL

const MAX_DECODE_DIM = 1400;
const SCANLINE_COUNT = 19;
// Center-outward scanline order reaches centered barcodes first for early consensus exit.
const SCANLINE_ORDER = new Uint8Array([
  9, 8, 10, 7, 11, 6, 12, 5, 13, 4, 14, 3, 15, 2, 16, 1, 17, 0, 18,
]);
const NATIVE_BARCODE_FORMATS = ["ean_13", "ean_8", "upc_a", "upc_e"];
const WORKER_IDLE_TIMEOUT_MS = 30000;
const WORKER_DECODE_TIMEOUT_MS = 10000;

let _scratch = null;
let _cachedDetectorCtor = null;
let _cachedDetectorPromise = null;

let _activeWorker = null;
let _idleTimer = null;
let _nextRequestId = 0;
let _workerLoadFailed = false;
let _workerEverResponded = false;
let _workerSupportsOffscreen2d = true;
const _pendingRequests = new Map();

function getScratch(minCapacity) {
  const needed = Math.max(1, minCapacity | 0);
  if (_scratch && _scratch.capacity >= needed) {
    return _scratch;
  }
  const capacity = Math.max(needed, MAX_DECODE_DIM);
  _scratch = {
    capacity,
    lum: new Float32Array(capacity),
    prefix: new Float64Array(capacity + 1),
    binary: new Uint8Array(capacity),
    runs: new Int32Array(capacity),
    colors: new Uint8Array(capacity),
    digits: new Uint8Array(13),
    matchL: { digit: -1, score: Infinity },
    matchG: { digit: -1, score: Infinity },
    matchDigit: -1,
    matchScore: Infinity,
    matchParity: 0,
  };
  return _scratch;
}

export function validateEanCheckDigit(code) {
  const digits = String(code || "").trim();
  const len = digits.length;
  if (len !== 8 && len !== 12 && len !== 13) {
    return false;
  }
  // Compute standard GS1 alternating weights from right-most payload digit (weight 3)
  let sum = 0;
  for (let i = len - 2, pos = 0; i >= 0; i -= 1, pos += 1) {
    const ch = digits.charCodeAt(i) - 48;
    if (ch < 0 || ch > 9) {
      return false;
    }
    sum += ch * ((pos & 1) === 0 ? 3 : 1);
  }
  const check = digits.charCodeAt(len - 1) - 48;
  if (check < 0 || check > 9) {
    return false;
  }
  const expected = (10 - (sum % 10)) % 10;
  return check === expected;
}

function isValidUpcE(code) {
  const digits = String(code || "").trim();
  if (digits.length === 6) {
    return /^\d{6}$/.test(digits);
  }
  if (!/^[01]\d{7}$/.test(digits)) {
    return false;
  }
  const ns = digits[0];
  const d1 = digits[1];
  const d2 = digits[2];
  const d3 = digits[3];
  const d4 = digits[4];
  const d5 = digits[5];
  const d6 = digits[6];
  const check = digits[7];
  let expanded;
  if (d6 === "0" || d6 === "1" || d6 === "2") {
    expanded = `${ns}${d1}${d2}${d6}0000${d3}${d4}${d5}${check}`;
  } else if (d6 === "3") {
    expanded = `${ns}${d1}${d2}${d3}00000${d4}${d5}${check}`;
  } else if (d6 === "4") {
    expanded = `${ns}${d1}${d2}${d3}${d4}00000${d5}${check}`;
  } else {
    expanded = `${ns}${d1}${d2}${d3}${d4}${d5}0000${d6}${check}`;
  }
  return validateEanCheckDigit(expanded);
}

function matchDigitInto(r0, r1, r2, r3, flatTable, out) {
  const total = r0 + r1 + r2 + r3;
  if (total < 4) return false;
  const s0 = (r0 * 7) / total;
  const s1 = (r1 * 7) / total;
  const s2 = (r2 * 7) / total;
  const s3 = (r3 * 7) / total;

  let bestDigit = -1;
  let bestScore = Infinity;

  for (let d = 0; d < 10; d += 1) {
    const base = d * 4;
    const d0 = Math.abs(s0 - flatTable[base]);
    if (d0 > 0.72) continue;
    const d1 = Math.abs(s1 - flatTable[base + 1]);
    if (d1 > 0.72) continue;
    const d2 = Math.abs(s2 - flatTable[base + 2]);
    if (d2 > 0.72) continue;
    const d3 = Math.abs(s3 - flatTable[base + 3]);
    if (d3 > 0.72) continue;
    const err = d0 + d1 + d2 + d3;
    if (err < bestScore) {
      bestScore = err;
      bestDigit = d;
    }
  }
  if (bestDigit < 0 || !Number.isFinite(bestScore) || bestScore > 1.45) {
    return false;
  }
  out.digit = bestDigit;
  out.score = bestScore;
  return true;
}

function matchLeftDigitInto(r0, r1, r2, r3, scratch) {
  const lOk = matchDigitInto(r0, r1, r2, r3, L_RUNS_FLAT, scratch.matchL);
  const gOk = matchDigitInto(r0, r1, r2, r3, G_RUNS_FLAT, scratch.matchG);
  if (!lOk && !gOk) return false;
  if (lOk && (!gOk || scratch.matchL.score <= scratch.matchG.score)) {
    scratch.matchDigit = scratch.matchL.digit;
    scratch.matchScore = scratch.matchL.score;
    scratch.matchParity = 0;
    return true;
  }
  scratch.matchDigit = scratch.matchG.digit;
  scratch.matchScore = scratch.matchG.score;
  scratch.matchParity = 1;
  return true;
}

function binarizeAdaptiveInto(lum, length, scratch) {
  if (length <= 0) return false;
  const prefix = scratch.prefix;
  const binary = scratch.binary;

  let minVal = Infinity;
  let maxVal = -Infinity;
  prefix[0] = 0;
  for (let i = 0; i < length; i += 1) {
    const v = lum[i];
    prefix[i + 1] = prefix[i] + v;
    if (v < minVal) minVal = v;
    if (v > maxVal) maxVal = v;
  }
  if (maxVal - minVal < 22) {
    return false; // Low-contrast blank row
  }

  const win = Math.max(15, Math.min(81, Math.round(length / 22) | 1));
  const half = win >> 1;
  for (let i = 0; i < length; i += 1) {
    const lo = i > half ? i - half : 0;
    const hi = i + half < length ? i + half : length - 1;
    const mean = (prefix[hi + 1] - prefix[lo]) / (hi - lo + 1);
    // Darker than local adaptive threshold => 1 (bar), lighter => 0 (space)
    binary[i] = lum[i] < mean * 0.96 ? 1 : 0;
  }
  return true;
}

function extractRunsInto(binary, length, runs, colors) {
  if (length <= 0) return 0;
  let count = 0;
  let cur = binary[0];
  let len = 1;
  for (let i = 1; i < length; i += 1) {
    const val = binary[i];
    if (val === cur) {
      len += 1;
    } else {
      runs[count] = len;
      colors[count] = cur;
      count += 1;
      cur = val;
      len = 1;
    }
  }
  runs[count] = len;
  colors[count] = cur;
  count += 1;
  return count;
}

function tryDecodeEanAt(runs, colors, runCount, startIdx, halfDigits, scratch, onHit) {
  // Expected: [bar, space, bar] start guard (3 runs) + 4*halfDigits left + 5 center + 4*halfDigits right + 3 end
  const totalRunsNeeded = 3 + halfDigits * 4 + 5 + halfDigits * 4 + 3;
  if (startIdx + totalRunsNeeded > runCount) return false;
  if (colors[startIdx] !== 1) return false;

  // Quiet zone before start guard (if leading space exists, check it is wide enough)
  const modGuess = (runs[startIdx] + runs[startIdx + 1] + runs[startIdx + 2]) / 3;
  if (modGuess < 0.9) return false;
  if (startIdx > 0 && runs[startIdx - 1] < modGuess * 2.5) return false;

  // Verify 101 start guard ratios
  for (let k = 0; k < 3; k += 1) {
    if (Math.abs(runs[startIdx + k] / modGuess - 1) > 0.7) return false;
  }

  let cursor = startIdx + 3;
  let parityMask = 0;
  let totalScore = 0;
  const digits = scratch.digits;
  const digitOffset = halfDigits === 6 ? 1 : 0;

  for (let i = 0; i < halfDigits; i += 1) {
    const r0 = runs[cursor];
    const r1 = runs[cursor + 1];
    const r2 = runs[cursor + 2];
    const r3 = runs[cursor + 3];
    cursor += 4;
    if (halfDigits === 6) {
      if (!matchLeftDigitInto(r0, r1, r2, r3, scratch)) return false;
      digits[digitOffset + i] = scratch.matchDigit;
      parityMask = (parityMask << 1) | scratch.matchParity;
      totalScore += scratch.matchScore;
    } else {
      if (!matchDigitInto(r0, r1, r2, r3, L_RUNS_FLAT, scratch.matchL)) return false;
      digits[i] = scratch.matchL.digit;
      totalScore += scratch.matchL.score;
    }
  }

  // Center guard 01010 (5 runs)
  const centerMod =
    (runs[cursor] + runs[cursor + 1] + runs[cursor + 2] + runs[cursor + 3] + runs[cursor + 4]) / 5;
  if (centerMod < 0.8) return false;
  for (let k = 0; k < 5; k += 1) {
    if (Math.abs(runs[cursor + k] / centerMod - 1) > 0.75) return false;
  }
  cursor += 5;

  const rightOffset = digitOffset + halfDigits;
  for (let i = 0; i < halfDigits; i += 1) {
    const r0 = runs[cursor];
    const r1 = runs[cursor + 1];
    const r2 = runs[cursor + 2];
    const r3 = runs[cursor + 3];
    cursor += 4;
    if (!matchDigitInto(r0, r1, r2, r3, R_RUNS_FLAT, scratch.matchL)) return false;
    digits[rightOffset + i] = scratch.matchL.digit;
    totalScore += scratch.matchL.score;
  }

  // End guard 101 (3 runs)
  const endMod = (runs[cursor] + runs[cursor + 1] + runs[cursor + 2]) / 3;
  if (endMod < 0.8) return false;
  for (let k = 0; k < 3; k += 1) {
    if (Math.abs(runs[cursor + k] / endMod - 1) > 0.75) return false;
  }
  if (cursor + 3 < runCount && runs[cursor + 3] < endMod * 2.5) return false;

  const totalDigits = halfDigits === 6 ? 13 : 8;
  if (halfDigits === 6) {
    const firstDigit = PARITY_MASK_TO_FIRST_DIGIT[parityMask];
    if (firstDigit < 0) return false;
    digits[0] = firstDigit;
  }

  // Validate GS1 check digit in-place before allocating the code string
  let sum = 0;
  for (let i = totalDigits - 2, pos = 0; i >= 0; i -= 1, pos += 1) {
    sum += digits[i] * ((pos & 1) === 0 ? 3 : 1);
  }
  if (digits[totalDigits - 1] !== (10 - (sum % 10)) % 10) {
    return false;
  }

  let code = "";
  for (let i = 0; i < totalDigits; i += 1) {
    code += String.fromCharCode(48 + digits[i]);
  }
  onHit(code, totalScore / (halfDigits * 2));
  return true;
}

function scanRunsForEan(runs, colors, runCount, scratch, onHit) {
  let hitCount = 0;
  for (let i = 0; i < runCount - 42; i += 1) {
    if (colors[i] !== 1) continue;
    if (tryDecodeEanAt(runs, colors, runCount, i, 6, scratch, onHit)) {
      hitCount += 1;
      continue;
    }
    if (tryDecodeEanAt(runs, colors, runCount, i, 4, scratch, onHit)) {
      hitCount += 1;
    }
  }
  return hitCount;
}

function scanScanlineInto(lum, length, scratch, onHit) {
  if (!binarizeAdaptiveInto(lum, length, scratch)) {
    return 0;
  }
  const binary = scratch.binary;
  const fwdCount = extractRunsInto(binary, length, scratch.runs, scratch.colors);
  const fwdHits = scanRunsForEan(scratch.runs, scratch.colors, fwdCount, scratch, onHit);
  if (fwdHits > 0) {
    return fwdHits;
  }

  // Reverse binarized scanline in-place for upside-down / 180-degree rotated barcodes
  for (let lo = 0, hi = length - 1; lo < hi; lo += 1, hi -= 1) {
    const tmp = binary[lo];
    binary[lo] = binary[hi];
    binary[hi] = tmp;
  }
  const revCount = extractRunsInto(binary, length, scratch.runs, scratch.colors);
  return scanRunsForEan(scratch.runs, scratch.colors, revCount, scratch, onHit);
}

export function decodeScanline(lum, length) {
  if (!lum || !length || length <= 0) {
    return [];
  }
  const scratch = getScratch(length);
  const hits = [];
  scanScanlineInto(lum, length, scratch, (code, avgScore) => {
    hits.push({ code, avgScore });
  });
  return hits;
}

export function decodeRgbaEan(rgba, width, height) {
  if (!rgba || !width || !height || width <= 0 || height <= 0) {
    return null;
  }
  if (rgba.length < width * height * 4) {
    return null;
  }

  const scratch = getScratch(Math.max(width, height));
  const lum = scratch.lum;
  const votes = new Map();
  let earlyWinner = null;

  const recordHit = (code, avgScore) => {
    let stats = votes.get(code);
    if (!stats) {
      stats = { count: 1, bestScore: avgScore };
      votes.set(code, stats);
    } else {
      stats.count += 1;
      if (avgScore < stats.bestScore) {
        stats.bestScore = avgScore;
      }
    }
    if (!earlyWinner && (stats.count >= 3 || (stats.count >= 2 && stats.bestScore < 0.25))) {
      earlyWinner = code;
    }
  };

  // Sample 19 horizontal scanlines across central 70% band (center-outward)
  for (let k = 0; k < SCANLINE_COUNT; k += 1) {
    const s = SCANLINE_ORDER[k];
    const y = Math.floor(height * (0.15 + (0.70 * s) / 18));
    const rowOff = y * width * 4;
    for (let x = 0; x < width; x += 1) {
      const idx = rowOff + x * 4;
      lum[x] = 0.299 * rgba[idx] + 0.587 * rgba[idx + 1] + 0.114 * rgba[idx + 2];
    }
    scanScanlineInto(lum, width, scratch, recordHit);
    if (earlyWinner) {
      return earlyWinner;
    }
  }

  // Sample 19 vertical scanlines across central 70% band (center-outward)
  for (let k = 0; k < SCANLINE_COUNT; k += 1) {
    const s = SCANLINE_ORDER[k];
    const x = Math.floor(width * (0.15 + (0.70 * s) / 18));
    for (let y = 0; y < height; y += 1) {
      const idx = (y * width + x) * 4;
      lum[y] = 0.299 * rgba[idx] + 0.587 * rgba[idx + 1] + 0.114 * rgba[idx + 2];
    }
    scanScanlineInto(lum, height, scratch, recordHit);
    if (earlyWinner) {
      return earlyWinner;
    }
  }

  let winner = null;
  let winnerWeight = -1;
  for (const [code, stats] of votes.entries()) {
    if (stats.count >= 2 || (stats.count === 1 && stats.bestScore < 0.35)) {
      const weight = stats.count * 10 - stats.bestScore;
      if (weight > winnerWeight) {
        winnerWeight = weight;
        winner = code;
      }
    }
  }
  return winner;
}

async function getNativeBarcodeDetector() {
  const DetectorCtor = globalThis.BarcodeDetector;
  if (typeof DetectorCtor !== "function") {
    return null;
  }
  if (_cachedDetectorCtor === DetectorCtor && _cachedDetectorPromise) {
    return _cachedDetectorPromise;
  }
  _cachedDetectorCtor = DetectorCtor;
  _cachedDetectorPromise = (async () => {
    try {
      let formats = NATIVE_BARCODE_FORMATS;
      if (typeof DetectorCtor.getSupportedFormats === "function") {
        const supported = await DetectorCtor.getSupportedFormats();
        if (Array.isArray(supported)) {
          formats = NATIVE_BARCODE_FORMATS.filter((fmt) => supported.includes(fmt));
          if (formats.length === 0) {
            return null;
          }
        }
      }
      return new DetectorCtor({ formats });
    } catch {
      return null;
    }
  })();
  return _cachedDetectorPromise;
}

async function detectWithNativeBarcodeDetector(imgSource) {
  const detector = await getNativeBarcodeDetector();
  if (!detector) {
    return null;
  }
  try {
    const codes = await detector.detect(imgSource);
    if (!Array.isArray(codes) || codes.length === 0) {
      return null;
    }
    for (let i = 0; i < codes.length; i += 1) {
      const entry = codes[i];
      const raw = String(entry?.rawValue || "").trim();
      if (!raw) continue;
      if (validateEanCheckDigit(raw)) {
        return raw;
      }
      if (entry?.format === "upc_e" && isValidUpcE(raw)) {
        return raw;
      }
    }
  } catch {
    // Fall through to Web Worker / pure-JS 1D decoder
  }
  return null;
}

function clearIdleTimer() {
  if (_idleTimer !== null) {
    clearTimeout(_idleTimer);
    _idleTimer = null;
  }
}

function terminateWorker(reason) {
  clearIdleTimer();
  const worker = _activeWorker;
  _activeWorker = null;
  if (worker) {
    worker.onmessage = null;
    worker.onerror = null;
    worker.onmessageerror = null;
    try {
      worker.terminate();
    } catch {
      // Ignore termination errors on already-closed workers
    }
  }
  if (_pendingRequests.size > 0) {
    const err = new Error(reason || "barcode_worker_terminated");
    const pending = Array.from(_pendingRequests.values());
    _pendingRequests.clear();
    for (const req of pending) {
      clearTimeout(req.timeoutId);
      req.reject(err);
    }
  }
}

function scheduleIdleTerminate() {
  clearIdleTimer();
  if (!_activeWorker || _pendingRequests.size > 0) {
    return;
  }
  _idleTimer = setTimeout(() => {
    _idleTimer = null;
    if (_pendingRequests.size === 0) {
      terminateWorker();
    }
  }, WORKER_IDLE_TIMEOUT_MS);
}

function getOrCreateWorker() {
  if (_workerLoadFailed || typeof globalThis.Worker !== "function") {
    return null;
  }
  if (_activeWorker) {
    return _activeWorker;
  }
  try {
    const worker = new Worker(new URL("./barcode-worker.js", import.meta.url), {
      type: "module",
    });
    worker.onmessage = (event) => {
      _workerEverResponded = true;
      const msg = event?.data;
      if (!msg || typeof msg.id !== "number") {
        return;
      }
      const req = _pendingRequests.get(msg.id);
      if (!req) {
        return;
      }
      _pendingRequests.delete(msg.id);
      clearTimeout(req.timeoutId);
      if (msg.ok) {
        req.resolve(msg.code || null);
      } else {
        req.reject(new Error(msg.error || "barcode_worker_error"));
      }
      scheduleIdleTerminate();
    };
    worker.onerror = () => {
      if (!_workerEverResponded) {
        _workerLoadFailed = true;
      }
      terminateWorker("barcode_worker_error");
    };
    worker.onmessageerror = () => {
      terminateWorker("barcode_worker_message_error");
    };
    _activeWorker = worker;
    return worker;
  } catch {
    _workerLoadFailed = true;
    return null;
  }
}

function decodeViaWorker(payload, transferables) {
  const worker = getOrCreateWorker();
  if (!worker) {
    return Promise.reject(new Error("barcode_worker_unavailable"));
  }
  clearIdleTimer();
  const id = (_nextRequestId += 1);

  return new Promise((resolve, reject) => {
    const timeoutId = setTimeout(() => {
      const req = _pendingRequests.get(id);
      if (!req) {
        return;
      }
      _pendingRequests.delete(id);
      terminateWorker("barcode_worker_timeout");
      reject(new Error("barcode_worker_timeout"));
    }, WORKER_DECODE_TIMEOUT_MS);

    _pendingRequests.set(id, { resolve, reject, timeoutId });

    try {
      worker.postMessage({ ...payload, id }, transferables);
    } catch (err) {
      _pendingRequests.delete(id);
      clearTimeout(timeoutId);
      if (_pendingRequests.size === 0 && !_workerEverResponded) {
        terminateWorker("barcode_worker_post_failed");
      } else {
        scheduleIdleTerminate();
      }
      reject(err instanceof Error ? err : new Error("barcode_worker_post_failed"));
    }
  });
}

async function createTransferableBitmap(imgSource, width, height, needsResize) {
  if (typeof globalThis.createImageBitmap !== "function") {
    return null;
  }
  if (needsResize) {
    try {
      return await globalThis.createImageBitmap(imgSource, {
        resizeWidth: width,
        resizeHeight: height,
        resizeQuality: "medium",
      });
    } catch {
      // Fall back to unresized ImageBitmap; worker OffscreenCanvas will downscale
    }
  }
  try {
    return await globalThis.createImageBitmap(imgSource);
  } catch {
    return null;
  }
}

function extractRgbaFromImageSource(imgSource, width, height) {
  if (typeof document !== "undefined" && typeof document.createElement === "function") {
    const canvas = document.createElement("canvas");
    try {
      canvas.width = width;
      canvas.height = height;
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      if (!ctx) return null;
      ctx.drawImage(imgSource, 0, 0, width, height);
      return ctx.getImageData(0, 0, width, height).data;
    } finally {
      canvas.width = 0;
      canvas.height = 0;
    }
  }
  if (typeof globalThis.OffscreenCanvas === "function") {
    const canvas = new globalThis.OffscreenCanvas(width, height);
    try {
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      if (!ctx) return null;
      ctx.drawImage(imgSource, 0, 0, width, height);
      return ctx.getImageData(0, 0, width, height).data;
    } finally {
      canvas.width = 0;
      canvas.height = 0;
    }
  }
  return null;
}

export async function decodeBarcodeFromImageSource(imgSource) {
  if (!imgSource) {
    return null;
  }
  const rawW = imgSource.videoWidth || imgSource.naturalWidth || imgSource.width || 0;
  const rawH = imgSource.videoHeight || imgSource.naturalHeight || imgSource.height || 0;
  if (!rawW || !rawH) {
    return null;
  }

  // Fast-path: run native BarcodeDetector directly on imgSource BEFORE creating any <canvas>
  const nativeCode = await detectWithNativeBarcodeDetector(imgSource);
  if (nativeCode) {
    return nativeCode;
  }

  const scale = Math.min(1, MAX_DECODE_DIM / Math.max(rawW, rawH));
  const width = Math.max(1, Math.round(rawW * scale));
  const height = Math.max(1, Math.round(rawH * scale));
  const canUseWorker = !_workerLoadFailed && typeof globalThis.Worker === "function";
  let shouldTryRgbaWorker = canUseWorker;

  // Preferred off-main-thread path: transfer ImageBitmap to Worker (OffscreenCanvas)
  if (
    canUseWorker &&
    _workerSupportsOffscreen2d &&
    typeof globalThis.OffscreenCanvas === "function" &&
    typeof globalThis.createImageBitmap === "function"
  ) {
    const bitmap = await createTransferableBitmap(imgSource, width, height, scale < 1);
    if (bitmap) {
      try {
        return await decodeViaWorker({ type: "bitmap", bitmap, width, height }, [bitmap]);
      } catch (err) {
        bitmap.close?.();
        const msg = err instanceof Error ? err.message : "";
        const errName = err instanceof Error ? err.name : "";
        if (
          msg === "offscreen_unavailable" ||
          msg === "offscreen_2d_unavailable" ||
          errName === "DataCloneError"
        ) {
          _workerSupportsOffscreen2d = false;
        } else {
          shouldTryRgbaWorker = false;
        }
      }
    }
  }

  let fallbackRgba = null;

  // Secondary off-main-thread path: extract RGBA on main thread and zero-copy transfer ArrayBuffer to Worker
  if (shouldTryRgbaWorker && !_workerLoadFailed && typeof globalThis.Worker === "function") {
    const rgba = extractRgbaFromImageSource(imgSource, width, height);
    if (!rgba) {
      return null;
    }
    const transferables = rgba.buffer instanceof ArrayBuffer ? [rgba.buffer] : [];
    try {
      return await decodeViaWorker(
        {
          type: "rgba",
          buffer: rgba.buffer,
          byteOffset: rgba.byteOffset,
          byteLength: rgba.byteLength,
          width,
          height,
        },
        transferables,
      );
    } catch {
      // Reuse RGBA buffer if it was not detached before failure; otherwise re-extract below
      if (rgba.byteLength > 0) {
        fallbackRgba = rgba;
      }
    }
  }

  // Transparent main-thread fallback
  if (!fallbackRgba) {
    fallbackRgba = extractRgbaFromImageSource(imgSource, width, height);
  }
  if (!fallbackRgba) {
    return null;
  }
  return decodeRgbaEan(fallbackRgba, width, height);
}
