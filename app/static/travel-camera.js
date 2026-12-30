// Takes photos of receipts with the camera of the computer. Whether a picture is good is decided here from its sharpness
// and stillness, so AI gets only the chosen one. If it cannot read it, the user is asked to take another.
// Only the frame in the middle is watched and stored: what moves around the receipt does not matter and stays private.
(() => {
  const dialog = document.querySelector("[data-camera]");
  const open = document.querySelector("[data-camera-open]");
  if (!travelReceipts || !navigator.mediaDevices?.getUserMedia) return;
  const { upload, read, tidy } = travelReceipts;
  const video = dialog.querySelector("video");
  const status = dialog.querySelector("[data-camera-status]");
  const auto = dialog.querySelector("[data-camera-auto]");
  const devices = dialog.querySelector("[data-camera-device]");
  const shots = dialog.querySelector("[data-camera-shots]");

  const EVERY = 120;       // ms between checks
  const FRAME = 0.6;       // part of the width inside the frame, see .camera-frame
  const W = 240;           // width of the small picture used for the checks
  const TILE = 8;          // the small picture is compared by tiles, single pixels of fine print change with every shake
  const STILL = 0.06;      // share of changed tiles that still counts as no movement
  const PAPER = 0.15;      // share of tiles that turned into paper since the empty scene
  const AWAY = 0.4;        // share of changed tiles that means the photographed receipt is gone
  const STILL_CHECKS = 3;  // how long it has to stay still
  const MIN_SHARPNESS = 60;

  let stream = null;
  let timer = 0;
  let busy = false;
  let previous = null;
  let empty = null;        // the scene before the first receipt
  let last = null;         // the scene of the last photo, until its receipt is taken away
  let away = 0;
  let reading = 0;
  let taken = 0;
  let still = 0;
  const small = document.createElement("canvas");

  // The part of the video inside the frame.
  function frame() {
    const width = Math.round(video.videoWidth * FRAME);
    return [Math.round((video.videoWidth - width) / 2), 0, width, video.videoHeight];
  }

  function look() {
    const [x0, y0, width, height] = frame();
    small.width = W;
    small.height = Math.round((W * height) / width);
    const context = small.getContext("2d", { willReadFrequently: true });
    context.drawImage(video, x0, y0, width, height, 0, 0, small.width, small.height);
    const { data } = context.getImageData(0, 0, small.width, small.height);
    const columns = Math.floor(small.width / TILE);
    const rows = Math.floor(small.height / TILE);
    const light = new Float32Array(columns * rows);
    const colours = new Float32Array(columns * rows * 3);
    const n = TILE * TILE;
    for (let y = 0; y < rows * TILE; y += 1) {
      for (let x = 0; x < columns * TILE; x += 1) {
        const i = (y * small.width + x) * 4;
        const tile = Math.floor(y / TILE) * columns + Math.floor(x / TILE);
        light[tile] += (data[i] * 3 + data[i + 1] * 6 + data[i + 2]) / (10 * n);
        for (let c = 0; c < 3; c += 1) colours[tile * 3 + c] += data[i + c] / n;
      }
    }
    // light and without a strong colour, unlike skin, wood and most clothes
    const paper = light.map((value, i) => {
      const rgb = colours.subarray(i * 3, i * 3 + 3);
      return value > 105 && Math.min(...rgb) > 0.62 * Math.max(...rgb) ? 1 : 0;
    });
    return { light, paper, columns, rows };
  }

  function difference(a, b, dx = 0, dy = 0) {
    if (!a || !b || a.light.length !== b.light.length) return 1;
    let changed = 0;
    let compared = 0;
    for (let y = Math.max(0, -dy); y < Math.min(a.rows, a.rows - dy); y += 1) {
      for (let x = Math.max(0, -dx); x < Math.min(a.columns, a.columns - dx); x += 1) {
        compared += 1;
        if (Math.abs(a.light[y * a.columns + x] - b.light[(y + dy) * a.columns + x + dx]) > 18) changed += 1;
      }
    }
    return changed / compared;
  }

  // The hand moves the receipt a little, that does not make it another one.
  function isAway(now) {
    for (let dy = -4; dy <= 4; dy += 2) for (let dx = -4; dx <= 4; dx += 2) if (difference(last, now, dx, dy) < AWAY) return false;
    return true;
  }

  function newPaper(now) {
    let found = 0;
    now.paper.forEach((paper, i) => { if (paper && Math.abs(now.light[i] - empty.light[i]) > 18) found += 1; });
    return found / now.paper.length;
  }

  // Variance of the Laplacian: a blurred picture has few edges.
  function sharpness(source) {
    const canvas = document.createElement("canvas");
    const side = Math.min(700, source.videoWidth || source.width);
    const width = source.videoWidth || source.width;
    const height = source.videoHeight || source.height;
    canvas.width = side;
    canvas.height = side;
    const context = canvas.getContext("2d", { willReadFrequently: true });
    // the middle at full size, making it smaller would hide the blur
    context.drawImage(source, (width - side) / 2, (height - side) / 2, side, side, 0, 0, side, side);
    const { data } = context.getImageData(0, 0, side, side);
    let sum = 0;
    let squares = 0;
    let n = 0;
    for (let y = 1; y < side - 1; y += 2) {
      for (let x = 1; x < side - 1; x += 2) {
        const i = (y * side + x) * 4 + 1; // green is enough
        const value = 4 * data[i] - data[i - 4] - data[i + 4] - data[i - side * 4] - data[i + side * 4];
        sum += value;
        squares += value * value;
        n += 1;
      }
    }
    return squares / n - (sum / n) ** 2;
  }

  const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

  async function best() {
    let chosen = null;
    let score = -1;
    for (let i = 0; i < 3; i += 1) {
      const canvas = document.createElement("canvas");
      const [x, y, width, height] = frame();
      canvas.width = width;
      canvas.height = height;
      canvas.getContext("2d").drawImage(video, x, y, width, height, 0, 0, width, height);
      const found = sharpness(canvas);
      if (found > score) [chosen, score] = [canvas, found];
      await wait(50);
    }
    return { canvas: chosen, score };
  }

  async function shoot(byHand) {
    if (busy || !stream) return;
    busy = true;
    try {
      const { canvas, score } = await best();
      if (!byHand && score < MIN_SHARPNESS) {
        still = 0;
        status.textContent = "Obraz je neostrý. Skús bloček oddialiť alebo viac osvetliť.";
        return;
      }
      last = look();
      away = 0;
      still = 0;
      const blob = await new Promise((resolve) => { canvas.toBlob(resolve, "image/jpeg", 0.92); });
      store(blob, canvas); // reading goes on while the next receipt is being prepared
      status.textContent = "Odfotené. Odlož bloček a prilož ďalší.";
    } finally {
      busy = false;
    }
  }

  async function store(blob, canvas) {
    const item = document.createElement("li");
    const picture = document.createElement("img");
    const label = document.createElement("span");
    const thumbnail = document.createElement("canvas");
    thumbnail.width = 120;
    thumbnail.height = Math.round((120 * canvas.height) / canvas.width);
    thumbnail.getContext("2d").drawImage(canvas, 0, 0, thumbnail.width, thumbnail.height);
    picture.src = thumbnail.toDataURL("image/jpeg");
    picture.alt = "";
    item.append(picture, label);
    shots.prepend(item);
    const say = (text, kind = "") => { label.textContent = text; item.className = kind; };
    say("Ukladám…");
    reading += 1;
    try {
      const body = new FormData();
      body.append("_csrf", upload.elements._csrf.value);
      body.append("payer", upload.elements.payer.value);
      const now = new Date();
      const time = [now.getHours(), now.getMinutes(), now.getSeconds()].map((x) => String(x).padStart(2, "0")).join("-");
      body.append("files", blob, `kamera ${time}.jpg`);
      const r = await fetch(`${upload.action}?kamera=1`, { method: "POST", body });
      const saved = await r.json().catch(() => ({}));
      if (!r.ok || !saved.ids?.length) throw new Error(saved.error || "Fotku sa nepodarilo uložiť.");
      taken += 1;
      if (!upload.dataset.ai) {
        say("Uložené, údaje vyplníš", "ok");
        return;
      }
      const started = Date.now();
      const seconds = () => Math.round((Date.now() - started) / 1000);
      say("Čítam… Môžeš fotiť ďalší.");
      const ticking = setInterval(() => say(`Čítam… ${seconds()} s. Môžeš fotiť ďalší.`), 1000);
      let cards;
      try {
        cards = await read(saved.ids[0]);
      } finally {
        clearInterval(ticking);
      }
      const failed = cards.find((card) => card.dataset.state === "failed");
      if (failed) say(failed.querySelector(".flash")?.textContent || "Nečitateľné, odfoť znova", "bad");
      else say(cards.length > 1 ? `Prečítané bločky: ${cards.length} (${seconds()} s)`
        : `Prečítané: ${cards[0].querySelector(".receipt-name b").textContent.trim()} (${seconds()} s)`, "ok");
    } catch (e) {
      say(e.message, "bad");
    } finally {
      reading -= 1;
      finish();
    }
  }

  // After the window is closed and the last photo is read.
  function finish() {
    if (taken && !reading && !dialog.open) tidy(`Odfotené bločky: ${taken}`);
  }

  function check() {
    if (busy || !video.videoWidth) return;
    const now = look();
    still = difference(now, previous) < STILL ? still + 1 : 0;
    previous = now;
    if (last) {
      away = isAway(now) ? away + 1 : 0;
      if (away > 1) last = null;
    }
    if (!auto.checked) {
      status.textContent = "Prilož bloček do rámu a klikni na Odfotiť.";
      return;
    }
    if (last) {
      status.textContent = "Odfotené. Odlož bloček a prilož ďalší.";
      return;
    }
    if (still < STILL_CHECKS) {
      if (still === 0) status.textContent = empty ? "Podrž bloček pokojne v ráme…" : "Nechaj rám chvíľu prázdny…";
      return;
    }
    if (!empty) empty = now;
    if (newPaper(now) < PAPER) status.textContent = "Prilož bloček do rámu.";
    else shoot(false);
  }

  function stop() {
    clearInterval(timer);
    stream?.getTracks().forEach((track) => track.stop());
    stream = null;
    video.srcObject = null;
  }

  async function start(deviceId) {
    stop();
    previous = empty = last = null;
    still = 0;
    status.textContent = "Zapínam kameru…";
    try {
      const size = { width: { ideal: 3840 }, height: { ideal: 2160 } };
      const started = await navigator.mediaDevices.getUserMedia({ video: deviceId ? { ...size, deviceId: { exact: deviceId } } : size });
      if (!dialog.open) { // closed while the browser was asking
        started.getTracks().forEach((track) => track.stop());
        return;
      }
      stream = started;
      video.srcObject = stream;
      await video.play();
      const current = stream.getVideoTracks()[0].getSettings().deviceId;
      const found = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
      devices.replaceChildren(...found.map((d, i) => new Option(d.label || `Kamera ${i + 1}`, d.deviceId, false, d.deviceId === current)));
      timer = setInterval(check, EVERY);
    } catch (e) {
      status.textContent = e.name === "NotAllowedError" ? "Prehliadač nemá povolenú kameru. Povoľ ju pri adrese stránky a skús to znova."
        : "Kameru sa nepodarilo zapnúť. Skontroluj, či ju nepoužíva iná aplikácia.";
    }
  }

  open.hidden = false;
  open.addEventListener("click", () => {
    if (!upload.elements.payer.reportValidity()) return;
    shots.replaceChildren();
    dialog.showModal();
    start();
  });
  devices.addEventListener("change", () => start(devices.value));
  dialog.querySelector("[data-camera-shoot]").addEventListener("click", () => shoot(true));
  dialog.querySelector("[data-camera-close]").addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    stop();
    finish();
  });
})();
