const INTERNAL_ORIGIN = "http://app.invalid";
const BLOCKED_PREFIXES = ["/login", "/register", "/bff", "/api"] as const;
const MAX_DECODE_ROUNDS = 5;
const ENCODED_CONTROL_CHAR_RE = /%(?:0[0-9a-f]|1[0-9a-f]|7f)/i;
const PERCENT_ENCODING_RE = /%[0-9a-f]{2}/i;

function hasRawControlChar(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code <= 0x1f || code === 0x7f) {
      return true;
    }
  }
  return false;
}

function hasControlChars(value: string): boolean {
  return hasRawControlChar(value) || ENCODED_CONTROL_CHAR_RE.test(value);
}

function hasBlockedPrefix(pathname: string): boolean {
  const lower = pathname.toLowerCase();
  return BLOCKED_PREFIXES.some((prefix) => lower === prefix || lower.startsWith(`${prefix}/`));
}

function getRawPathPortion(raw: string): string {
  const queryIndex = raw.indexOf("?");
  const hashIndex = raw.indexOf("#");
  if (queryIndex === -1 && hashIndex === -1) {
    return raw;
  }
  if (queryIndex === -1) {
    return raw.slice(0, hashIndex);
  }
  if (hashIndex === -1) {
    return raw.slice(0, queryIndex);
  }
  return raw.slice(0, Math.min(queryIndex, hashIndex));
}

function safeDecodeComponent(value: string): string | null {
  try {
    return decodeURIComponent(value);
  } catch {
    return null;
  }
}

function isSafeDecodedPathname(pathname: string): boolean {
  let current = pathname;
  for (let round = 0; round < MAX_DECODE_ROUNDS; round += 1) {
    const decoded = safeDecodeComponent(current);
    if (decoded === null) {
      return false;
    }
    if (
      hasControlChars(decoded) ||
      decoded.includes("\\") ||
      !decoded.startsWith("/") ||
      decoded.startsWith("//")
    ) {
      return false;
    }

    let recheck: URL;
    try {
      recheck = new URL(decoded, INTERNAL_ORIGIN);
    } catch {
      return false;
    }
    if (
      recheck.origin !== INTERNAL_ORIGIN ||
      recheck.protocol !== "http:" ||
      recheck.host !== "app.invalid" ||
      recheck.username !== "" ||
      recheck.password !== ""
    ) {
      return false;
    }
    if (hasBlockedPrefix(recheck.pathname)) {
      return false;
    }

    if (decoded === current || !PERCENT_ENCODING_RE.test(decoded)) {
      return true;
    }
    current = decoded;
  }
  return false;
}

export function sanitizeNext(raw: string | null | undefined): string {
  if (typeof raw !== "string" || raw === "") {
    return "/";
  }
  if (hasControlChars(raw)) {
    return "/";
  }
  if (!raw.startsWith("/") || raw.startsWith("//")) {
    return "/";
  }
  if (getRawPathPortion(raw).includes("\\")) {
    return "/";
  }

  let parsed: URL;
  try {
    parsed = new URL(raw, INTERNAL_ORIGIN);
  } catch {
    return "/";
  }

  if (
    parsed.origin !== INTERNAL_ORIGIN ||
    parsed.protocol !== "http:" ||
    parsed.host !== "app.invalid" ||
    parsed.username !== "" ||
    parsed.password !== ""
  ) {
    return "/";
  }

  if (!isSafeDecodedPathname(parsed.pathname)) {
    return "/";
  }

  const decodedSearch = safeDecodeComponent(parsed.search);
  const decodedHash = safeDecodeComponent(parsed.hash);
  if (decodedSearch === null || decodedHash === null) {
    return "/";
  }
  if (hasControlChars(decodedSearch) || hasControlChars(decodedHash)) {
    return "/";
  }

  return `${parsed.pathname}${parsed.search}${parsed.hash}`;
}

export function getNextFromSearch(search: string): string {
  if (!search || search === "?") {
    return "/";
  }
  const query = search.startsWith("?") ? search.slice(1) : search;
  const segments = query.split("&");
  const matches: string[] = [];

  for (const segment of segments) {
    if (segment === "") {
      continue;
    }
    const separatorIndex = segment.indexOf("=");
    const rawKey = separatorIndex === -1 ? segment : segment.slice(0, separatorIndex);
    const decodedKey = safeDecodeComponent(rawKey.replace(/\+/g, " "));
    if (decodedKey === "next") {
      matches.push(separatorIndex === -1 ? "" : segment.slice(separatorIndex + 1));
    }
  }

  if (matches.length !== 1) {
    return "/";
  }

  const decodedValue = safeDecodeComponent((matches[0] ?? "").replace(/\+/g, " "));
  if (decodedValue === null) {
    return "/";
  }
  return sanitizeNext(decodedValue);
}

export function buildLoginPath(location: {
  pathname: string;
  search: string;
  hash: string;
}): string {
  const target = sanitizeNext(`${location.pathname}${location.search}${location.hash}`);
  if (target === "/") {
    return "/login";
  }
  return `/login?next=${encodeURIComponent(target)}`;
}

export function buildAuthLink(path: "/login" | "/register", search: string): string {
  const next = getNextFromSearch(search);
  if (next === "/") {
    return path;
  }
  return `${path}?next=${encodeURIComponent(next)}`;
}
