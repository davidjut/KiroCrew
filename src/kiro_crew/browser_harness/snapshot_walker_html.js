// The `read` op's html format for `snapshot_walker.js`: a scrubbed copy of one
// document's light DOM. Not a script on its own: for an html read alone, ops.py
// `_load_walker` splices it into the walker at the walker's include line (the
// whole walker rides on every call's 64 KiB IPC line, so the other calls skip
// it). It runs in the walker's closure and uses its helpers (`inputType`,
// `scanFrames`, `secretish`, `insideSecretEditable`). Keep it to function and
// `var` declarations.
  // A parsed path with the value of each `;name=value` path parameter
  // (`;jsessionid=`) blanked up to the next `/` or `;`, and everything after a
  // percent-encoded `?` or `#` (any depth: `%3F`, `%253F`) dropped, since the
  // parser leaves an encoded query inside the path, `&` and `=` encoded too.
  function scrubPath(p) {
    var m = /%(25)*(3f|23)/i.exec(p);
    if (m) p = p.slice(0, m.index + m[0].length);
    return p.replace(/;([^=\/;]*)=[^\/;]*/g, ";$1=");
  }

  // The names of a query or fragment, each with an empty value, joined by `&`.
  // Only a component whose name (before its first `=`) is not empty and holds
  // no `/`, `?` or `;`, with something other than `=` after the `=`, keeps its
  // name, and only when the decoded name holds none of `/?#;&=%` either: a
  // bare component (`?BARETOKEN`, `#section`, a padded `?dG9rZW4=`, a routed
  // `#/reset/TOKEN?lang=en`, encoded or not) may be the value itself.
  function paramNames(s) {
    var out = [];
    s.split("&").forEach(function (c) {
      if (/^[^=\/?;]+=+[^=]/.test(c)) new URLSearchParams(c).forEach(function (_v, k) {
        if (!/[\/?#;&=%]/.test(k)) out.push(encodeURIComponent(k) + "=");
      });
    });
    return out.join("&");
  }

  // A URL as the browser's own parser reads it against `base`, the base URL
  // of the read root's own document, so every spelling it accepts (`\` for
  // `/`, tabs, leading controls, `@` inside a password) is read the same way
  // here. An `http:` or
  // `https:` URL comes back absolute with its host, its path (`scrubPath`) and
  // its query and fragment parameter names (`paramNames`); every value and the
  // userinfo are dropped. Any other scheme (`data:`, `javascript:`, `blob:`,
  // `mailto:`) keeps only the scheme and its colon, since the rest is the
  // payload. A value the parser refuses is blanked whole.
  function scrubUrl(v, base) {
    var u;
    try { u = new URL(v, base); } catch (e) { return ""; }
    if (u.protocol !== "http:" && u.protocol !== "https:") return u.protocol;
    var out = u.protocol + "//" + u.host + scrubPath(u.pathname);
    if (u.search !== "") out += "?" + paramNames(u.search.slice(1));
    if (u.hash !== "") out += "#" + paramNames(u.hash.slice(1));
    return out;
  }

  // A candidate list (`srcset`, `imagesrcset`) read
  // one entry at a time as the HTML srcset grammar reads it: a URL runs to the
  // first whitespace (trailing commas end it), its descriptor to the next
  // comma. Each URL goes through `scrubUrl`; a descriptor is kept only when it
  // is a width (a whole number and `w`) or a density (an unsigned HTML number
  // and `x`: `1.5x`, `.5x`, `1e1x`).
  function scrubSrcset(v, base) {
    var out = [], i = 0, n = v.length;
    while (i < n) {
      while (i < n && /[\s,]/.test(v.charAt(i))) i++;
      if (i >= n) break;
      var j = i;
      while (j < n && !/\s/.test(v.charAt(j))) j++;
      var url = v.slice(i, j), desc = "";
      if (/,$/.test(url)) url = url.replace(/,+$/, "");
      else {
        var k = v.indexOf(",", j);
        if (k === -1) k = n;
        desc = v.slice(j, k);
        j = k;
      }
      i = j;
      out.push(scrubUrl(url, base) + (/^\s*(\d+w|(\d+(\.\d+)?|\.\d+)([eE][-+]?\d+)?x)\s*$/.test(desc) ? " " + desc.trim() : ""));
    }
    return out.join(", ");
  }

  // The attributes an html read keeps, matched on the full lowercased name,
  // never a pattern; every other one (`data-*`, `style`, `on*`, `srcdoc`, a
  // custom name) is removed. Free text kept here (`title`, `alt`,
  // `aria-label`) gets only the gateway's redaction, as page text does.
  var KEPT_ATTRS = {
    id: 1, "class": 1, role: 1, name: 1, type: 1, "for": 1, lang: 1, dir: 1, hidden: 1,
    title: 1, alt: 1, placeholder: 1, tabindex: 1, disabled: 1, checked: 1, selected: 1,
    readonly: 1, required: 1, multiple: 1, open: 1, method: 1, rel: 1, target: 1, width: 1,
    height: 1, colspan: 1, rowspan: 1, headers: 1, scope: 1, label: 1,
    "aria-label": 1, "aria-labelledby": 1, "aria-describedby": 1, "aria-description": 1,
    "aria-details": 1, "aria-hidden": 1, "aria-expanded": 1, "aria-selected": 1,
    "aria-checked": 1, "aria-pressed": 1, "aria-disabled": 1, "aria-current": 1,
    "aria-haspopup": 1, "aria-controls": 1, "aria-owns": 1, "aria-level": 1, "aria-live": 1,
    "aria-atomic": 1, "aria-relevant": 1, "aria-busy": 1, "aria-modal": 1,
    "aria-required": 1, "aria-invalid": 1, "aria-errormessage": 1, "aria-readonly": 1,
    "aria-sort": 1, "aria-orientation": 1, "aria-multiselectable": 1, "aria-autocomplete": 1,
    "aria-activedescendant": 1, "aria-valuemin": 1, "aria-valuemax": 1, "aria-posinset": 1,
    "aria-setsize": 1, "aria-colcount": 1, "aria-colindex": 1, "aria-colspan": 1,
    "aria-rowcount": 1, "aria-rowindex": 1, "aria-rowspan": 1, "aria-roledescription": 1,
    "aria-placeholder": 1, "aria-keyshortcuts": 1
  };
  // Attributes whose value is a URL, rebuilt by `scrubUrl`, or a candidate
  // list, rebuilt entry by entry by `scrubSrcset`.
  var URL_ATTRS = {
    href: 1, src: 1, action: 1, formaction: 1, poster: 1, cite: 1, "xlink:href": 1
  };
  var SRCSET_ATTRS = { srcset: 1, imagesrcset: 1 };
  var VALUE_KEPT_TYPES = { submit: 1, button: 1, reset: 1 };
  var RAW_TEXT_TAGS = {
    script: 1, style: 1, xmp: 1, iframe: 1, noembed: 1,
    noframes: 1, noscript: 1, plaintext: 1, textarea: 1
  };
  // A `meta` keeps its `content` only when every name it carries is on one of
  // these fixed lists (`refresh`, `set-cookie` and `csrf-*` never are), and
  // the naming attributes stay with it; a URL-valued one is rebuilt.
  var META_KEYS = ["name", "property", "http-equiv", "itemprop"];
  var META_NAMES = {
    description: 1, keywords: 1, author: 1, viewport: 1, robots: 1, googlebot: 1,
    "theme-color": 1, "color-scheme": 1, referrer: 1, generator: 1, "application-name": 1,
    "format-detection": 1, "content-type": 1, "content-language": 1, "default-style": 1,
    "x-ua-compatible": 1, "og:title": 1, "og:description": 1, "og:type": 1,
    "og:site_name": 1, "og:locale": 1, "og:image:alt": 1, "og:image:width": 1,
    "og:image:height": 1, "og:image:type": 1, "twitter:card": 1, "twitter:title": 1,
    "twitter:description": 1, "twitter:site": 1, "twitter:creator": 1,
    "twitter:image:alt": 1, "article:published_time": 1, "article:modified_time": 1,
    "article:section": 1, "article:tag": 1
  };
  var META_URL_NAMES = {
    "og:url": 1, "og:image": 1, "og:image:url": 1, "og:image:secure_url": 1, "og:video": 1,
    "og:video:url": 1, "og:video:secure_url": 1, "og:audio": 1, "og:audio:url": 1,
    "og:audio:secure_url": 1, "twitter:image": 1, "twitter:image:src": 1,
    "twitter:player": 1, "article:author": 1
  };
  function owns(table, key) { return Object.prototype.hasOwnProperty.call(table, key); }

  function dropAttr(el, attr) {
    try { el.removeAttributeNode(attr); } catch (e) { el.removeAttributeNS(attr.namespaceURI, attr.localName); }
  }
  function strip(el) { Array.prototype.slice.call(el.attributes).forEach(function (t) { dropAttr(el, t); }); }

  // The `content` a `meta` keeps (rebuilt by `scrubUrl` for a URL-valued
  // name), or null when it keeps none.
  function metaContent(el, base) {
    var named = false, url = false;
    for (var k = 0; k < META_KEYS.length; k++) {
      var v = el.getAttribute(META_KEYS[k]);
      if (v == null) continue;
      v = v.trim().toLowerCase();
      named = true;
      if (owns(META_URL_NAMES, v)) url = true;
      else if (!owns(META_NAMES, v)) return null;
    }
    var content = el.getAttribute("content");
    if (!named || content == null) return null;
    return url ? scrubUrl(content, base) : content;
  }

  // Keep only the listed attributes of one copied element, URLs rebuilt.
  // `value` stays only on an input whose value is its visible button label.
  // Written and removed through the Attr node (by its namespace and local name
  // where an engine refuses that node), never `setAttribute(name)` or
  // `removeAttribute(name)`: the HTML parser
  // accepts names such as `@keydown` that an engine checking the XML Name rule
  // refuses in `setAttribute`, which would fail the whole read, and
  // `removeAttribute` lowercases the name it looks for, so a mixed-case name set
  // by script would stay.
  function scrubAttrs(el, tag, base) {
    var meta = tag === "meta" ? metaContent(el, base) : null;
    var keepValue = tag === "input" && owns(VALUE_KEPT_TYPES, inputType(el));
    var attrs = Array.prototype.slice.call(el.attributes || []);
    for (var a = 0; a < attrs.length; a++) {
      var attr = attrs[a], name = attr.name.toLowerCase();
      if (owns(SRCSET_ATTRS, name)) attr.value = scrubSrcset(attr.value, base);
      else if (owns(URL_ATTRS, name)) attr.value = scrubUrl(attr.value, base);
      else if (meta !== null && name === "content") attr.value = meta;
      else if (!(owns(KEPT_ATTRS, name) || (name === "value" && keepValue) ||
        (meta !== null && META_KEYS.indexOf(name) !== -1))) dropAttr(el, attr);
    }
  }

  // Scrub one copied subtree in place: script, style and the other raw-text
  // bodies, every attribute off the lists, comments, and the same inside every
  // `template`'s content. No secret check runs here: those ran on the live
  // nodes (`blankProtected`), which `template` content is not part of. A
  // change to a `select` or an option can make the engine copy the chosen
  // option into a customizable select's `selectedcontent` as new nodes, so
  // what each `selectedcontent` holds at the end and the first pass did not
  // reach is scrubbed too.
  function scrubCopy(top, base) {
    var els = Array.prototype.slice.call(top.querySelectorAll("*"));
    if (top.nodeType === 1) els.unshift(top);
    els.forEach(function (el) { scrubEl(el, base); });
    var done = new Set(els);
    Array.prototype.forEach.call(top.querySelectorAll("selectedcontent *"), function (el) {
      if (!done.has(el)) scrubEl(el, base);
    });
    var doc = top.ownerDocument || top;
    var comments = [], walk = doc.createTreeWalker(top, 128);
    while (walk.nextNode()) comments.push(walk.currentNode);
    for (var c = 0; c < comments.length; c++) comments[c].parentNode.removeChild(comments[c]);
  }

  function scrubEl(el, base) {
    var tag = (el.localName || "").toLowerCase();
    // The HTML parser keeps fallback markup in raw-text bodies as one text
    // node, so a field-by-field scrub cannot reach credentials inside it.
    if (owns(RAW_TEXT_TAGS, tag)) el.textContent = "";
    scrubAttrs(el, tag, base);
    if (tag === "template" && el.content) scrubCopy(el.content, base);
  }

  // Empty every copied node the text read withholds, decided on the live node
  // before the copy loses an attribute (`secretish` reads `autocomplete` and the
  // quick-ask marker): text inside a secret-named editable field, slotted into
  // one, or under one through an inherited `contenteditable`, and every text
  // and every attribute under a secret-named `select`. The copy has no layout or
  // shadow roots; the deep copy walks in the same order as the original, and a
  // copy whose nodes do not pair with the live ones is emptied whole. Nothing
  // changes until the walk ends, and every text is emptied before an attribute
  // goes: an option losing `selected` makes the engine copy the newly chosen
  // option's content into a customizable select's `selectedcontent`, nodes this
  // walk never paired, so that copy finds the texts already empty, and what
  // each such `selectedcontent` holds at the end loses its texts and attributes
  // too.
  function blankProtected(live, copy) {
    var a = (live.ownerDocument || document).createTreeWalker(live, 13), b = copy.ownerDocument.createTreeWalker(copy, 13);
    var hits = [], bare = [], n, m;
    for (n = a.currentNode, m = b.currentNode; n && m; n = a.nextNode(), m = b.nextNode()) {
      if (n.nodeType !== m.nodeType || n.localName !== m.localName) break;
      if (insideSecretEditable(n)) hits.push(m);
      // The select a node lies under, searched from its parent: a select is
      // not under itself, so it keeps its own attributes.
      var select = n.parentElement && n.parentElement.closest("select");
      if (select && secretish(select)) (n.nodeType !== 1 ? hits : bare).push(m);
    }
    if (n || m) hits = [copy];
    hits.forEach(function (x) { x.textContent = ""; });
    bare.forEach(strip);
    bare.forEach(function (x) {
      if (x.localName !== "selectedcontent") return;
      Array.prototype.forEach.call(x.querySelectorAll("*"), strip);
      for (var w = copy.ownerDocument.createTreeWalker(x, 12); w.nextNode();) w.currentNode.data = "";
    });
  }

  // The root serialized from a copy in a document with no window: nothing in the
  // copy loads, runs or upgrades, and the live DOM is never touched. The copy is
  // scrubbed first (`scrubCopy`). It is the light DOM of one document: shadow
  // roots and frame documents are not in it, and `skippedFrames` counts the
  // frames left out.
  // Every URL resolves against the root's own document, so a ref inside a
  // same-origin frame reads that frame's links against the frame's base URL.
  function readHtml(root) {
    root = root || document.documentElement;
    var copy = document.implementation.createHTMLDocument("").importNode(root, true);
    blankProtected(root, copy);
    scrubCopy(copy, (root.ownerDocument || document).baseURI);
    return { content: copy.outerHTML || "", skippedFrames: scanFrames(root).seen };
  }
  // This half is spliced in only for an html read, so on this walker `read`
  // serializes instead of reading text.
  readText = readHtml;
