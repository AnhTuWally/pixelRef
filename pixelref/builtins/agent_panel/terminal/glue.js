// The page side of the Agent panel's terminal: xterm.js, joined to Python through QWebChannel.
//
// Python -> page: configure(json) creates or restyles the terminal (and updates clickable
// fileExtensions); output(base64) is what the program wrote (raw bytes, base64 so any byte
// survives); pasteText(text) pastes; focusTerminal().
// Page -> Python: ready(), input(text) (keys, as text), inputBinary(text) (bytes 0-255 as chars),
// resize(cols, rows), copy(text), requestPaste(), openUrl(url), openFile(target).
(function () {
  "use strict";
  let bridge = null;
  let term = null;
  let fit = null;
  let fileLinkRegex = null;
  const pending = [];

  function escapeRegex(text) {
    return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function buildFileLinkRegex(extensions) {
    const schemePart = "([a-zA-Z][a-zA-Z0-9+.-]*:\\/\\/[^\\s\"'<>`()\\[\\]{}]+)";
    const cleaned = Array.isArray(extensions)
      ? Array.from(new Set(extensions
          .map(function (ext) { return String(ext || "").trim().replace(/^\./, "").toLowerCase(); })
          .filter(Boolean)))
          .sort(function (a, b) { return b.length - a.length; })
      : [];
    if (!cleaned.length) {
      return new RegExp(schemePart, "gi");
    }
    const extAlt = cleaned.map(escapeRegex).join("|");
    const locSuffix = "(?::\\d+(?::\\d+)?|#L\\d+(?:-L?\\d+)?)?";
    const quotedDouble = "\"([^\"\\r\\n]+\\.(?:" + extAlt + ")" + locSuffix + ")\"";
    const quotedSingle = "'([^'\\r\\n]+\\.(?:" + extAlt + ")" + locSuffix + ")'";
    const unquoted = "((?:~\\/|\\/|\\.\\.?\\/|(?:[A-Za-z0-9_.+-]+\\/)*)[A-Za-z0-9_.+-]+\\.(?:"
      + extAlt + ")" + locSuffix + ")(?![A-Za-z0-9_])";
    return new RegExp(schemePart + "|" + quotedDouble + "|" + quotedSingle + "|" + unquoted, "gi");
  }

  function getWindowedLineStrings(lineIndex, terminal) {
    const buffer = terminal.buffer.active;
    let start = lineIndex;
    let end = lineIndex;
    let line = buffer.getLine(lineIndex);
    const parts = [];
    if (!line) return [parts, start];
    const current = line.translateToString(true);
    if (line.isWrapped && current[0] !== " ") {
      let total = 0;
      while ((line = buffer.getLine(--start)) && total < 2048) {
        const text = line.translateToString(true);
        total += text.length;
        parts.push(text);
        if (!line.isWrapped || text.indexOf(" ") !== -1) break;
      }
      parts.reverse();
    }
    parts.push(current);
    let total = 0;
    while ((line = buffer.getLine(++end)) && line.isWrapped && total < 2048) {
      const text = line.translateToString(true);
      total += text.length;
      parts.push(text);
      if (text.indexOf(" ") !== -1) break;
    }
    return [parts, start];
  }

  function mapStrIdx(terminal, lineIndex, colIndex, offset) {
    const buffer = terminal.buffer.active;
    const cell = buffer.getNullCell();
    let col = colIndex;
    let row = lineIndex;
    let remaining = offset;
    while (remaining > 0) {
      const line = buffer.getLine(row);
      if (!line) return [-1, -1];
      for (let x = col; x < line.length; x++) {
        line.getCell(x, cell);
        const chars = cell.getChars();
        if (cell.getWidth()) {
          remaining -= chars.length || 1;
          if (x === line.length - 1 && chars === "") {
            const next = buffer.getLine(row + 1);
            if (next && next.isWrapped) {
              next.getCell(0, cell);
              if (cell.getWidth() === 2) remaining += 1;
            }
          }
        }
        if (remaining < 0) return [row, x];
      }
      row++;
      col = 0;
    }
    return [row, col];
  }

  function provideFileLinks(bufferLineNumber, callback) {
    if (!term || !fileLinkRegex) { callback(undefined); return; }
    const [parts, startLine] = getWindowedLineStrings(bufferLineNumber - 1, term);
    const text = parts.join("");
    if (!text) { callback(undefined); return; }
    const regex = new RegExp(fileLinkRegex.source, fileLinkRegex.flags);
    const links = [];
    let match;
    while ((match = regex.exec(text)) !== null) {
      let target = "";
      let startIdx = match.index;
      if (match[1]) {
        if (!/^file:\/\//i.test(match[1])) continue;  // http/https/etc.: handled by WebLinksAddon or ignored
        target = match[1].replace(/[.,;:!?]+$/, "");
      } else if (match[2] || match[3]) {
        const inner = match[2] || match[3];
        if (!inner || inner.indexOf("://") !== -1) continue;
        target = inner;
        startIdx = match.index + 1;  // exclude opening quote
      } else if (match[4]) {
        const prev = match.index > 0 ? text[match.index - 1] : "";
        if (prev && /[A-Za-z0-9_@:]/.test(prev)) continue;
        target = match[4];
      }
      if (!target) continue;
      const [startRow, startCol] = mapStrIdx(term, startLine, 0, startIdx);
      const [endRow, endCol] = mapStrIdx(term, startRow, startCol, target.length);
      if (startRow === -1 || startCol === -1 || endRow === -1 || endCol === -1) continue;
      links.push({
        range: {
          start: { x: startCol + 1, y: startRow + 1 },
          end: { x: endCol, y: endRow + 1 },
        },
        text: target,
        activate: function (_event, linkText) { bridge.openFile(linkText); },
      });
    }
    callback(links.length ? links : undefined);
  }

  function bytesOf(b64) {
    const text = atob(b64);
    const bytes = new Uint8Array(text.length);
    for (let i = 0; i < text.length; i++) bytes[i] = text.charCodeAt(i);
    return bytes;
  }

  function write(b64) {
    if (term) term.write(bytesOf(b64));
    else pending.push(b64);
  }

  function refit() {
    if (!fit || !term) return;
    try { fit.fit(); } catch (e) { /* hidden: no size yet */ }
  }

  function copySelection() {
    const text = term.getSelection();
    if (text) bridge.copy(text);
    return !!text;
  }

  function create(cfg) {
    document.body.style.setProperty("--bg", cfg.theme.background);
    fileLinkRegex = buildFileLinkRegex(cfg.fileExtensions);
    term = new Terminal({
      theme: cfg.theme,
      fontFamily: cfg.fontFamily,
      fontSize: cfg.fontSize,
      scrollback: cfg.scrollback,
      cursorBlink: true,
      allowProposedApi: true,
      macOptionIsMeta: true,
      linkHandler: {
        allowNonHttpProtocols: true,
        activate: function (_event, uri) {
          if (/^(?:https?:\/\/|file:\/)/i.test(uri)) bridge.openUrl(uri);
        },
      },
    });
    fit = new FitAddon.FitAddon();
    term.loadAddon(fit);
    term.loadAddon(new WebLinksAddon.WebLinksAddon(function (event, uri) { bridge.openUrl(uri); }));
    term.registerLinkProvider({ provideLinks: provideFileLinks });
    term.open(document.getElementById("terminal"));

    term.attachCustomKeyEventHandler(function (e) {
      if (e.type === "keydown" && e.ctrlKey && e.shiftKey && !e.altKey) {
        if (e.code === "KeyC") { e.preventDefault(); copySelection(); return false; }
        if (e.code === "KeyV") { e.preventDefault(); bridge.requestPaste(); return false; }
      }
      return true;
    });
    // The scrollbar stays visible while there are lines above the screen (none in an empty
    // terminal or a full-screen program's alternate buffer).
    function updateScrollback() {
      document.body.classList.toggle("has-scrollback", term.buffer.active.baseY > 0);
    }
    term.onWriteParsed(updateScrollback);
    term.onScroll(updateScrollback);
    term.buffer.onBufferChange(updateScrollback);
    term.onResize(updateScrollback);

    term.onData(function (data) { bridge.input(data); });
    term.onBinary(function (data) { bridge.inputBinary(data); });
    term.onResize(function (size) { bridge.resize(size.cols, size.rows); });

    // Right-click: copy the selection if there is one, else paste (like most terminals).
    document.addEventListener("contextmenu", function (e) {
      e.preventDefault();
      if (!copySelection()) bridge.requestPaste();
      else term.clearSelection();
    });

    let queued = false;
    new ResizeObserver(function () {
      if (queued) return;
      queued = true;
      requestAnimationFrame(function () { queued = false; refit(); });
    }).observe(document.getElementById("terminal"));

    refit();
    bridge.resize(term.cols, term.rows);
    while (pending.length) term.write(bytesOf(pending.shift()));
    term.focus();
  }

  function configure(json) {
    const cfg = JSON.parse(json);
    fileLinkRegex = buildFileLinkRegex(cfg.fileExtensions);
    if (!term) { create(cfg); return; }
    document.body.style.setProperty("--bg", cfg.theme.background);
    term.options.theme = cfg.theme;
    term.options.fontFamily = cfg.fontFamily;
    term.options.fontSize = cfg.fontSize;
    refit();
  }

  new QWebChannel(qt.webChannelTransport, function (channel) {
    bridge = channel.objects.bridge;
    bridge.configure.connect(configure);
    bridge.output.connect(write);
    bridge.pasteText.connect(function (text) { if (term) term.paste(text); });
    bridge.focusTerminal.connect(function () { if (term) term.focus(); });
    bridge.ready();
  });
})();
