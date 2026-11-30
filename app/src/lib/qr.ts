/**
 * Минимальный генератор QR-кодов (ISO/IEC 18004, Byte mode, Error Correction Level L, версии 1–10)
 * без внешних зависимостей — для SVG QR-кода ссылки-приглашения с телефона.
 */

// [version, totalCodewords, ecPerBlock, g1Blocks, g1Data, g2Blocks, g2Data, alignmentCenters]
type Spec = [number, number, number, number, number, number, number, number[]];

const SPECS: Spec[] = [
  [1, 26, 7, 1, 19, 0, 0, []],
  [2, 44, 10, 1, 34, 0, 0, [6, 18]],
  [3, 70, 15, 1, 55, 0, 0, [6, 22]],
  [4, 100, 20, 1, 80, 0, 0, [6, 26]],
  [5, 134, 26, 1, 108, 0, 0, [6, 30]],
  [6, 172, 18, 2, 68, 0, 0, [6, 34]],
  [7, 196, 20, 2, 78, 0, 0, [6, 22, 38]],
  [8, 242, 24, 2, 97, 0, 0, [6, 24, 42]],
  [9, 292, 30, 2, 116, 0, 0, [6, 26, 46]],
  [10, 346, 18, 2, 68, 2, 69, [6, 28, 50]],
];

// Таблицы GF(256) с примитивным полиномом x^8 + x^4 + x^3 + x^2 + 1 (0x11d)
const EXP = new Uint8Array(512);
const LOG = new Uint8Array(256);
{
  let x = 1;
  for (let i = 0; i < 255; i++) {
    EXP[i] = x;
    LOG[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
  for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
}

function gfMul(a: number, b: number): number {
  return a === 0 || b === 0 ? 0 : EXP[LOG[a] + LOG[b]];
}

function rsGenerator(degree: number): Uint8Array {
  let poly = new Uint8Array([1]);
  for (let i = 0; i < degree; i++) {
    const next = new Uint8Array(poly.length + 1);
    const factor = EXP[i];
    for (let j = 0; j < poly.length; j++) {
      next[j] ^= poly[j];
      next[j + 1] ^= gfMul(poly[j], factor);
    }
    poly = next;
  }
  return poly;
}

function rsRemainder(data: Uint8Array, ecLen: number): Uint8Array {
  const gen = rsGenerator(ecLen);
  const res = new Uint8Array(ecLen);
  for (const byte of data) {
    const factor = byte ^ res[0];
    res.copyWithin(0, 1);
    res[ecLen - 1] = 0;
    for (let i = 0; i < ecLen; i++) res[i] ^= gfMul(gen[i + 1], factor);
  }
  return res;
}

function encodeData(bytes: Uint8Array, spec: Spec): Uint8Array {
  const [ver, , ecPerBlock, g1B, g1D, g2B, g2D] = spec;
  const dataCap = g1B * g1D + g2B * g2D;
  const bits: number[] = [];
  const push = (val: number, len: number) => {
    for (let i = len - 1; i >= 0; i--) bits.push((val >>> i) & 1);
  };
  push(0b0100, 4); // Byte mode
  push(bytes.length, ver >= 10 ? 16 : 8);
  for (const b of bytes) push(b, 8);
  const maxBits = dataCap * 8;
  const term = Math.min(4, maxBits - bits.length);
  for (let i = 0; i < term; i++) bits.push(0);
  while (bits.length % 8 !== 0) bits.push(0);
  const data = new Uint8Array(dataCap);
  for (let i = 0; i < bits.length; i += 8) {
    let v = 0;
    for (let j = 0; j < 8; j++) v = (v << 1) | bits[i + j];
    data[i >> 3] = v;
  }
  let padIdx = 0;
  for (let i = bits.length >> 3; i < dataCap; i++) {
    data[i] = padIdx++ & 1 ? 0x11 : 0xec;
  }

  // Разбиение на блоки + Reed-Solomon + чередование (interleaving)
  const dataBlocks: Uint8Array[] = [];
  const ecBlocks: Uint8Array[] = [];
  let offset = 0;
  for (let i = 0; i < g1B; i++) {
    const blk = data.subarray(offset, offset + g1D);
    offset += g1D;
    dataBlocks.push(blk);
    ecBlocks.push(rsRemainder(blk, ecPerBlock));
  }
  for (let i = 0; i < g2B; i++) {
    const blk = data.subarray(offset, offset + g2D);
    offset += g2D;
    dataBlocks.push(blk);
    ecBlocks.push(rsRemainder(blk, ecPerBlock));
  }

  const out: number[] = [];
  const maxD = Math.max(g1D, g2D);
  for (let i = 0; i < maxD; i++) {
    for (const blk of dataBlocks) if (i < blk.length) out.push(blk[i]);
  }
  for (let i = 0; i < ecPerBlock; i++) {
    for (const blk of ecBlocks) out.push(blk[i]);
  }
  return new Uint8Array(out);
}

function formatBits(mask: number): number {
  const data = (0b01 << 3) | (mask & 7); // EC level L = 01
  let rem = data << 10;
  for (let i = 14; i >= 10; i--) {
    if ((rem >>> i) & 1) rem ^= 0x537 << (i - 10);
  }
  return ((data << 10) | rem) ^ 0x5412;
}

function versionBits(ver: number): number {
  let rem = ver << 12;
  for (let i = 17; i >= 12; i--) {
    if ((rem >>> i) & 1) rem ^= 0x1f25 << (i - 12);
  }
  return (ver << 12) | rem;
}

const MASKS: ((r: number, c: number) => boolean)[] = [
  (r, c) => (r + c) % 2 === 0,
  (r) => r % 2 === 0,
  (_r, c) => c % 3 === 0,
  (r, c) => (r + c) % 3 === 0,
  (r, c) => (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0,
  (r, c) => ((r * c) % 2) + ((r * c) % 3) === 0,
  (r, c) => (((r * c) % 2) + ((r * c) % 3)) % 2 === 0,
  (r, c) => (((r + c) % 2) + ((r * c) % 3)) % 2 === 0,
];

function penalty(m: boolean[][]): number {
  const n = m.length;
  let score = 0;
  // Rule 1: длинные одноцветные отрезки
  for (let r = 0; r < n; r++) {
    let runR = 1;
    let runC = 1;
    for (let c = 1; c < n; c++) {
      if (m[r][c] === m[r][c - 1]) runR++;
      else {
        if (runR >= 5) score += 3 + (runR - 5);
        runR = 1;
      }
      if (m[c][r] === m[c - 1][r]) runC++;
      else {
        if (runC >= 5) score += 3 + (runC - 5);
        runC = 1;
      }
    }
    if (runR >= 5) score += 3 + (runR - 5);
    if (runC >= 5) score += 3 + (runC - 5);
  }
  // Rule 2: блоки 2×2
  for (let r = 0; r < n - 1; r++) {
    for (let c = 0; c < n - 1; c++) {
      const v = m[r][c];
      if (v === m[r][c + 1] && v === m[r + 1][c] && v === m[r + 1][c + 1]) score += 3;
    }
  }
  // Rule 4: баланс тёмных модулей
  let dark = 0;
  for (const row of m) for (const v of row) if (v) dark++;
  const pct = (dark * 100) / (n * n);
  score += Math.floor(Math.abs(pct - 50) / 5) * 10;
  return score;
}

/** Построить матрицу QR-кода (true — чёрный модуль) или null, если строка длиннее 271 байта. */
export function qrMatrix(text: string): boolean[][] | null {
  const bytes = new TextEncoder().encode(text);
  const spec = SPECS.find(([ver, , , g1B, g1D, g2B, g2D]) => {
    const cap = g1B * g1D + g2B * g2D;
    const overhead = ver >= 10 ? 3 : 2;
    return bytes.length + overhead <= cap;
  });
  if (!spec) return null;

  const [ver, , , , , , , align] = spec;
  const size = 17 + 4 * ver;
  const mod: boolean[][] = Array.from({ length: size }, () => Array<boolean>(size).fill(false));
  const func: boolean[][] = Array.from({ length: size }, () => Array<boolean>(size).fill(false));

  const setFunc = (r: number, c: number, val: boolean) => {
    if (r >= 0 && r < size && c >= 0 && c < size) {
      mod[r][c] = val;
      func[r][c] = true;
    }
  };

  // Finder patterns + separators
  const finder = (tr: number, tc: number) => {
    for (let dr = -1; dr <= 7; dr++) {
      for (let dc = -1; dc <= 7; dc++) {
        const inside = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6;
        const on = inside && (dr === 0 || dr === 6 || dc === 0 || dc === 6 || (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4));
        setFunc(tr + dr, tc + dc, on);
      }
    }
  };
  finder(0, 0);
  finder(0, size - 7);
  finder(size - 7, 0);

  // Timing patterns
  for (let i = 8; i < size - 8; i++) {
    setFunc(6, i, i % 2 === 0);
    setFunc(i, 6, i % 2 === 0);
  }

  // Alignment patterns
  for (const r of align) {
    for (const c of align) {
      if ((r === 6 && c === 6) || (r === 6 && c === size - 7) || (r === size - 7 && c === 6)) continue;
      for (let dr = -2; dr <= 2; dr++) {
        for (let dc = -2; dc <= 2; dc++) {
          const dist = Math.max(Math.abs(dr), Math.abs(dc));
          setFunc(r + dr, c + dc, dist !== 1);
        }
      }
    }
  }

  // Reserve format info + dark module
  for (let i = 0; i <= 8; i++) {
    if (!func[8][i]) setFunc(8, i, false);
    if (!func[i][8]) setFunc(i, 8, false);
  }
  for (let i = 0; i < 8; i++) {
    setFunc(8, size - 1 - i, false);
    setFunc(size - 1 - i, 8, false);
  }
  setFunc(size - 8, 8, true);

  // Version info (V >= 7)
  if (ver >= 7) {
    const vbits = versionBits(ver);
    for (let i = 0; i < 18; i++) {
      const bit = ((vbits >>> i) & 1) === 1;
      const a = Math.floor(i / 3);
      const b = size - 11 + (i % 3);
      setFunc(a, b, bit);
      setFunc(b, a, bit);
    }
  }

  // Place data bits in zigzag columns
  const codewords = encodeData(bytes, spec);
  let bitIdx = 0;
  const totalBits = codewords.length * 8;
  let upward = true;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    for (let step = 0; step < size; step++) {
      const r = upward ? size - 1 - step : step;
      for (let dx = 0; dx < 2; dx++) {
        const c = right - dx;
        if (func[r][c]) continue;
        let bit = false;
        if (bitIdx < totalBits) {
          bit = ((codewords[bitIdx >> 3] >>> (7 - (bitIdx & 7))) & 1) === 1;
          bitIdx++;
        }
        mod[r][c] = bit;
      }
    }
    upward = !upward;
  }

  // Выбираем лучшую из 8 масок
  let best: boolean[][] | null = null;
  let bestScore = Infinity;
  for (let m = 0; m < 8; m++) {
    const fn = MASKS[m];
    const cand = mod.map((row, r) => row.map((v, c) => (func[r][c] ? v : fn(r, c) ? !v : v)));
    const fbits = formatBits(m);
    for (let i = 0; i <= 5; i++) cand[8][i] = ((fbits >>> (14 - i)) & 1) === 1;
    cand[8][7] = ((fbits >>> 8) & 1) === 1;
    cand[8][8] = ((fbits >>> 7) & 1) === 1;
    cand[7][8] = ((fbits >>> 6) & 1) === 1;
    for (let i = 0; i <= 5; i++) cand[5 - i][8] = ((fbits >>> (5 - i)) & 1) === 1;
    for (let i = 0; i < 8; i++) cand[8][size - 1 - i] = ((fbits >>> i) & 1) === 1;
    for (let i = 0; i < 7; i++) cand[size - 1 - i][8] = ((fbits >>> (14 - i)) & 1) === 1;
    const sc = penalty(cand);
    if (sc < bestScore) {
      bestScore = sc;
      best = cand;
    }
  }
  return best;
}

/** SVG path и viewBox (с тихой зоной 4 модуля) для встраивания прямо в шаблон Vue. */
export function qrSvg(text: string, quiet = 4): { viewBox: string; path: string; size: number } | null {
  const m = qrMatrix(text);
  if (!m) return null;
  const n = m.length;
  const total = n + quiet * 2;
  const cmds: string[] = [];
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) {
      if (m[r][c]) cmds.push(`M${c + quiet},${r + quiet}h1v1h-1z`);
    }
  }
  return { viewBox: `0 0 ${total} ${total}`, path: cmds.join(""), size: n };
}
