/** Module Web Worker for off-main-thread EAN-13 / EAN-8 / UPC-A barcode decoding. */
import { decodeRgbaEan } from "./barcode-decoder.js";

function decodeBitmapInWorker(bitmap, width, height) {
  if (typeof OffscreenCanvas !== "function") {
    return { ok: false, code: null, error: "offscreen_unavailable" };
  }
  const rawW = width || bitmap.width || 0;
  const rawH = height || bitmap.height || 0;
  if (!rawW || !rawH) {
    return { ok: true, code: null, error: null };
  }
  const targetW = Math.max(1, Math.round(rawW));
  const targetH = Math.max(1, Math.round(rawH));
  const canvas = new OffscreenCanvas(targetW, targetH);
  try {
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    if (!ctx) {
      return { ok: false, code: null, error: "offscreen_2d_unavailable" };
    }
    ctx.drawImage(bitmap, 0, 0, targetW, targetH);
    const imgData = ctx.getImageData(0, 0, targetW, targetH);
    const code = decodeRgbaEan(imgData.data, targetW, targetH);
    return { ok: true, code, error: null };
  } finally {
    canvas.width = 0;
    canvas.height = 0;
  }
}

self.onmessage = (event) => {
  const msg = event?.data;
  if (!msg || typeof msg.id !== "number") {
    return;
  }
  const { id, type } = msg;
  try {
    if (type === "bitmap" && msg.bitmap) {
      try {
        const result = decodeBitmapInWorker(msg.bitmap, msg.width, msg.height);
        self.postMessage({
          id,
          ok: result.ok,
          code: result.code,
          error: result.error,
        });
      } finally {
        msg.bitmap.close?.();
      }
      return;
    }

    if (type === "rgba" && msg.buffer && msg.width > 0 && msg.height > 0) {
      const byteOffset = msg.byteOffset || 0;
      const byteLength =
        typeof msg.byteLength === "number"
          ? msg.byteLength
          : msg.buffer.byteLength - byteOffset;
      const rgba = new Uint8ClampedArray(msg.buffer, byteOffset, byteLength);
      const code = decodeRgbaEan(rgba, msg.width, msg.height);
      self.postMessage({ id, ok: true, code, error: null });
      return;
    }

    self.postMessage({ id, ok: false, code: null, error: "invalid_payload" });
  } catch (err) {
    self.postMessage({
      id,
      ok: false,
      code: null,
      error: err instanceof Error ? err.message : "decode_failed",
    });
  }
};
