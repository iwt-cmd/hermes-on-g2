/** Buffer G2 mic PCM (16 kHz s16le mono) and package it as WAV. */

export class Recorder {
  private chunks: Int16Array[] = [];
  private startedAt = 0;
  recording = false;

  start() {
    this.chunks = [];
    this.startedAt = Date.now();
    this.recording = true;
  }

  push(pcm: Int16Array) {
    if (this.recording) this.chunks.push(pcm.slice());
  }

  get seconds() {
    return this.recording ? Math.floor((Date.now() - this.startedAt) / 1000) : 0;
  }

  /** Stop and return a WAV, or null if the clip is too short / silent. */
  stop(): ArrayBuffer | null {
    this.recording = false;
    const samples = this.chunks.reduce((n, c) => n + c.length, 0);
    if (samples / 16000 < 0.4 || rms(this.chunks) < 0.008) return null;
    return toWav(this.chunks, samples);
  }
}

function rms(chunks: Int16Array[]): number {
  let sum = 0;
  let n = 0;
  for (const c of chunks) {
    for (let i = 0; i < c.length; i++) {
      const s = c[i] / 32768;
      sum += s * s;
    }
    n += c.length;
  }
  return n ? Math.sqrt(sum / n) : 0;
}

function toWav(chunks: Int16Array[], samples: number, rate = 16000): ArrayBuffer {
  const buf = new ArrayBuffer(44 + samples * 2);
  const v = new DataView(buf);
  const str = (o: number, s: string) => [...s].forEach((ch, i) => v.setUint8(o + i, ch.charCodeAt(0)));
  str(0, "RIFF");
  v.setUint32(4, 36 + samples * 2, true);
  str(8, "WAVE");
  str(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  str(36, "data");
  v.setUint32(40, samples * 2, true);
  let o = 44;
  for (const c of chunks) for (let i = 0; i < c.length; i++, o += 2) v.setInt16(o, c[i], true);
  return buf;
}

/** Whisper's classic hallucinations on near-silence. */
const HALLUCINATIONS = [/^\s*thank(s| you)( for watching)?[.!\s]*$/i, /^\s*(you|bye)[.!\s]*$/i, /^[\s.,!?]*$/];

export function cleanTranscript(t: string): string {
  const s = t.trim();
  return HALLUCINATIONS.some((re) => re.test(s)) ? "" : s;
}
