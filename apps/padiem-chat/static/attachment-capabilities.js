(() => {
  "use strict";

  const freezeFormat = (format) => Object.freeze({
    ...format,
    extensions: Object.freeze([...(format.extensions || [])]),
    mediaTypes: Object.freeze([...(format.mediaTypes || [])]),
  });

  const images = Object.freeze([
    freezeFormat({ label: "JPEG", extensions: [".jpg", ".jpeg"], mediaTypes: ["image/jpeg"] }),
    freezeFormat({ label: "PNG", extensions: [".png"], mediaTypes: ["image/png"] }),
    freezeFormat({ label: "WebP", extensions: [".webp"], mediaTypes: ["image/webp"] }),
  ]);

  const textDocuments = Object.freeze([
    freezeFormat({ label: "TXT", extensions: [".txt"], mediaTypes: ["text/plain"] }),
    freezeFormat({ label: "Markdown", extensions: [".md", ".markdown"], mediaTypes: ["text/markdown"] }),
    freezeFormat({ label: "CSV", extensions: [".csv"], mediaTypes: ["text/csv"] }),
    freezeFormat({ label: "JSON", extensions: [".json"], mediaTypes: ["application/json"] }),
  ]);

  const binaryDocuments = Object.freeze([
    freezeFormat({ label: "PDF", extensions: [".pdf"], mediaTypes: ["application/pdf"] }),
    freezeFormat({ label: "DOCX", extensions: [".docx"], mediaTypes: ["application/vnd.openxmlformats-officedocument.wordprocessingml.document"] }),
    freezeFormat({ label: "PPTX", extensions: [".pptx"], mediaTypes: ["application/vnd.openxmlformats-officedocument.presentationml.presentation"] }),
    freezeFormat({ label: "HWPX", extensions: [".hwpx"], mediaTypes: ["application/hwp+zip"] }),
    freezeFormat({ label: "XLSX", extensions: [".xlsx"], mediaTypes: ["application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"] }),
  ]);

  // #4379 removed the PADIEM byte total for an image or a binary document, and
  // #5734 removed the ones that counted a document's own length — the 96 KiB and
  // 40,000-character text bounds. The platform request limit and the Provider's
  // own limit are the real ceilings, and each reports itself. This file
  // therefore carries no size or length number for any attachment kind.
  const allDocuments = Object.freeze([...textDocuments, ...binaryDocuments]);

  // #2824: the runtime is the authority for whether binary parsing can run in
  // this deployment. Until the health check succeeds, do not promise binary
  // formats whose configured file lane has not yet been confirmed.
  let binaryEnabled = false;
  let fileLaneEnabled = false;
  // #261102: the server stays the authority for the per-message attachment
  // count; this cached copy only lets the picker pre-cap the selection.
  let maxPerMessage;

  function activeDocuments() {
    return binaryEnabled || fileLaneEnabled ? allDocuments : textDocuments;
  }

  function buildAccept() {
    const acceptedTokens = [];
    [...images, ...activeDocuments()].forEach((format) => {
      format.mediaTypes.forEach((value) => acceptedTokens.push(value));
      format.extensions.forEach((value) => acceptedTokens.push(value));
    });
    // Let an older HWP be selected so the user receives the HWPX guidance.
    acceptedTokens.push(".hwp");
    return Array.from(new Set(acceptedTokens)).join(",");
  }

  const MEDIA_TYPE_BY_EXTENSION = new Map();
  [...images, ...allDocuments].forEach((format) => {
    const mediaType = format.mediaTypes[0];
    format.extensions.forEach((extension) => MEDIA_TYPE_BY_EXTENSION.set(extension, mediaType));
  });

  function mediaTypeForName(name) {
    const lower = String(name || "").toLowerCase();
    const dot = lower.lastIndexOf(".");
    return dot < 0 ? null : (MEDIA_TYPE_BY_EXTENSION.get(lower.slice(dot)) || null);
  }

  // The formats a conversation attachment can take, as dotted suffixes for the
  // shared PC picker (pc-file-exchange.js reads file extensions only).
  function pickerExtensions() {
    const list = [];
    [...images, ...allDocuments].forEach((format) => {
      format.extensions.forEach((extension) => {
        if (list.indexOf(extension) < 0) list.push(extension);
      });
    });
    return list;
  }

  const labelsFor = (formats, separator) => formats.map((format) => format.label).join(separator);

  function copy(lang) {
    const language = lang === "en" ? "en" : "ko";
    const imageLabels = labelsFor(images, language === "en" ? ", " : "·");
    const documentLabels = labelsFor(activeDocuments(), language === "en" ? ", " : "·");
    const textLabels = labelsFor(textDocuments, language === "en" ? ", " : "·");
    const binaryLabels = labelsFor(binaryDocuments, language === "en" ? ", " : "·");
    const documentDetail = binaryEnabled ? `${textLabels}; ${binaryLabels}` : documentLabels;

    if (language === "en") {
      return Object.freeze({
        imageFormats: imageLabels,
        documentFormats: documentLabels,
        idleNote: `Attach one image (${imageLabels}) or document (${documentLabels}).`,
        fileButtonTitle: `Attach one image (${imageLabels}) or document (${documentDetail}).`,
        unsupportedFormat: `This file type cannot be attached. Check the supported file types.`,
      });
    }

    return Object.freeze({
      imageFormats: imageLabels,
      documentFormats: documentLabels,
      // #261102: the composer no longer promises "one at a time" — the count
      // is the server's per-message cap, surfaced only when a pick exceeds it.
      idleNote: `사진(${imageLabels}) 또는 문서(${documentLabels})를 첨부할 수 있습니다.`,
      fileButtonTitle: `사진(${imageLabels}) 또는 문서(${documentDetail})를 첨부합니다.`,
      unsupportedFormat: `이 파일은 첨부할 수 없는 형식입니다. 첨부할 수 있는 파일 종류를 확인해 주세요.`,
    });
  }

  window.PadiemAttachmentCapabilities = Object.freeze({
    images,
    textDocuments,
    binaryDocuments,
    allDocuments,
    get accept() {
      return buildAccept();
    },
    mediaTypeForName,
    pickerExtensions,
    get binarySupported() {
      return binaryEnabled;
    },
    get fileLaneSupported() { return fileLaneEnabled; },
    setFileLaneSupport(value) { fileLaneEnabled = value === true; },
    get maxPerMessage() { return maxPerMessage ?? null; },
    get countLimitKnown() { return maxPerMessage !== undefined; },
    setMaxPerMessage(value) {
      const count = Number(value);
      maxPerMessage = value === null ? null : Number.isSafeInteger(count) && count >= 1 ? count : undefined;
    },
    setBinarySupport(value) {
      binaryEnabled = value !== false;
    },
    copy,
  });
})();
