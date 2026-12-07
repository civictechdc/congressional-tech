import {useEffect, useId, useRef, useState} from 'react';
import type {MouseEvent as ReactMouseEvent} from 'react';
import {
  DEFAULT_PREVIEW_CARD_WIDTH,
  applyMarkRange,
  buildPreviewSnippet,
  computePreviewPosition,
  parseMarkParam,
  parseMarkUnitParam,
  resolveCitationTarget,
  resolveMarkRange,
  sanitizeCitationHref,
  spliceInlineCitations,
  type CitationPreviewData,
  type InlineCitationRef,
  type OffsetUnit,
  type TextRange,
} from './inline-citations.ts';

const SHOW_DELAY_MS = 250;
const HIDE_GRACE_MS = 200;

export interface InlineCitationTextProps {
  body: string;
  refs?: readonly InlineCitationRef[];
  /** Explicit `?mark=start-end` range; defaults to reading `window.location.search` in the browser. */
  mark?: string | null;
  /** Explicit `?mt=` text anchor; defaults to reading `window.location.search` in the browser. */
  markText?: string | null;
  /** Explicit coordinate unit (`'codepoints' | 'utf16' | 'auto'`); defaults to `?mu=` param or `'auto'`. */
  markOffsetUnit?: OffsetUnit;
  /** Native quote pieces verified against this rendered text, mapped to UTF-16. */
  markSegments?: readonly TextRange[];
  /** Whether `?mt=` may relocate a drifted `?mark=` span when direct coordinates do not match (default `true`). */
  allowMarkQuoteFallback?: boolean;
  resolveHref?: (ref: InlineCitationRef) => string | null | undefined;
  onCitationClick?: (ref: InlineCitationRef, event: ReactMouseEvent<HTMLAnchorElement>) => void;
  /** Opt-in stale-offset repair; defaults to `false` so verified rendition coordinates never relocate onto other occurrences. */
  reanchor?: boolean;
  /** Show an accessible status notice when a valid `?mark=` range cannot resolve in `body`. Defaults to `true`. */
  showUnavailableMarkNotice?: boolean;
  className?: string;
}

function readWindowMarkParams(): {mark: string | null; markText: string | null; markUnit: 'codepoints' | 'utf16' | null} {
  if (typeof window === 'undefined') return {mark: null, markText: null, markUnit: null};
  try {
    const params = new URLSearchParams(window.location.search);
    return {
      mark: params.get('mark'),
      markText: params.get('mt'),
      markUnit: parseMarkUnitParam(params.get('mu')),
    };
  } catch {
    return {mark: null, markText: null, markUnit: null};
  }
}

/**
 * XSS-safe pure-React renderer for legal/congressional body text with
 * single-pass spliced inline citations and `?mark=start-end` passage highlight
 * + smooth scroll-into-view.
 */
export function InlineCitationText({
  body,
  refs = [],
  mark,
  markText,
  markOffsetUnit,
  markSegments,
  allowMarkQuoteFallback = true,
  resolveHref,
  onCitationClick,
  reanchor = false,
  showUnavailableMarkNotice = true,
  className,
}: InlineCitationTextProps) {
  const firstMarkRef = useRef<HTMLElement | null>(null);
  const windowParams = mark === undefined && markText === undefined && markOffsetUnit === undefined
    ? readWindowMarkParams()
    : null;
  const rawMark = mark !== undefined ? mark : (windowParams?.mark ?? null);
  const rawMarkText = markText !== undefined ? markText : (windowParams?.markText ?? null);
  const effectiveMarkUnit: OffsetUnit = markOffsetUnit ?? windowParams?.markUnit ?? 'auto';
  const parsedMark = parseMarkParam(rawMark);
  const resolvedMark = markSegments?.[0] ?? resolveMarkRange(parsedMark, rawMarkText, body, effectiveMarkUnit, {
    allowQuoteFallback: allowMarkQuoteFallback,
  });
  const markUnavailable = Boolean(parsedMark && !resolvedMark);

  useEffect(() => {
    if (!resolvedMark || typeof window === 'undefined') return;
    const el = firstMarkRef.current;
    if (!el) return;
    let flashTimer: number | null = null;
    const raf = window.requestAnimationFrame(() => {
      if (typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({behavior: 'smooth', block: 'center'});
      } else if (typeof window.scrollTo === 'function' && typeof el.getBoundingClientRect === 'function') {
        const rect = el.getBoundingClientRect();
        window.scrollTo({top: Math.max(0, window.scrollY + rect.top - 96), behavior: 'smooth'});
      }
      el.classList.add('archive-citation-mark-flash');
      flashTimer = window.setTimeout(() => {
        el.classList.remove('archive-citation-mark-flash');
      }, 1600);
    });
    return () => {
      window.cancelAnimationFrame(raf);
      if (flashTimer !== null) window.clearTimeout(flashTimer);
    };
  }, [rawMark, rawMarkText, resolvedMark?.start, resolvedMark?.end]);

  if (!body) return null;

  const spliced = spliceInlineCitations(body, refs, {reanchor});
  const segments = applyMarkRange(spliced, markSegments ?? resolvedMark);
  const firstMarkIndex = segments.findIndex(seg => seg.marked);
  const firstMarkOffset = firstMarkIndex >= 0 ? segments[firstMarkIndex].offset : null;

  // Group contiguous segments belonging to the same citation ref so a partial
  // ?mark= inside a citation renders ONE anchor wrapping an inner <mark>.
  type RenderRun =
    | {kind: 'plain'; seg: (typeof segments)[number]}
    | {kind: 'citation'; ref: InlineCitationRef; parts: Array<(typeof segments)[number]>};

  const runs: RenderRun[] = [];
  for (const seg of segments) {
    if (seg.kind === 'citation' && seg.ref) {
      const prev = runs[runs.length - 1];
      if (prev && prev.kind === 'citation' && prev.ref === seg.ref) {
        prev.parts.push(seg);
      } else {
        runs.push({kind: 'citation', ref: seg.ref, parts: [seg]});
      }
    } else {
      runs.push({kind: 'plain', seg});
    }
  }

  const renderMarkable = (seg: (typeof segments)[number], key: string) => {
    if (!seg.marked) {
      return <span key={key}>{seg.text}</span>;
    }
    return (
      <mark
        key={key}
        data-citation-mark
        className="archive-citation-mark"
        ref={el => {
          if (seg.offset === firstMarkOffset) firstMarkRef.current = el;
        }}
      >
        {seg.text}
      </mark>
    );
  };

  return (
    <div
      className={className ? `archive-citation-body ${className}` : 'archive-citation-body'}
      data-inline-citation-body
      style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}
    >
      {markUnavailable && showUnavailableMarkNotice && (
        <p role="status" className="archive-source-meta" data-citation-mark-unavailable>
          Linked passage highlight ({rawMark}) is unavailable in this text.
        </p>
      )}
      {runs.map(run => {
        if (run.kind === 'plain') {
          const {seg} = run;
          return renderMarkable(seg, `${seg.offset}-${seg.end}-plain-${seg.marked ? 'm' : 'p'}`);
        }
        const {ref, parts} = run;
        const runKey = `${parts[0].offset}-${parts[parts.length - 1].end}-cite`;
        const {href, citeKey} = resolveCitationTarget(ref, resolveHref);
        const isResolved = ref.resolved !== false && Boolean(href);
        const title = ref.label
          ? `${citeKey ? `${citeKey} — ` : ''}${ref.label}`
          : (citeKey ? `${citeKey}${isResolved ? '' : ' — not resolved'}` : undefined);
        const children = parts.map(part =>
          renderMarkable(part, `${part.offset}-${part.end}-${part.marked ? 'm' : 'p'}`),
        );

        if (href) {
          const isExternal = /^https?:\/\//i.test(href);
          return (
            <a
              key={runKey}
              href={href}
              className={isResolved ? 'archive-citation-link' : 'archive-citation-link archive-citation-link-unresolved'}
              title={title}
              data-cite={citeKey || undefined}
              data-cite-label={ref.label || undefined}
              data-cite-snippet={ref.snippet || undefined}
              data-cite-effective={ref.effective_date || undefined}
              data-cite-kind={ref.kind || undefined}
              data-cite-sha256={ref.text_sha256 || undefined}
              target={isExternal ? '_blank' : undefined}
              rel={isExternal ? 'noreferrer' : undefined}
              onClick={onCitationClick ? event => {
                if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                onCitationClick(ref, event);
              } : undefined}
            >
              {children}
            </a>
          );
        }
        return (
          <span
            key={runKey}
            className="archive-citation-link archive-citation-link-unresolved"
            title={title}
            data-cite-unresolved={citeKey || undefined}
          >
            {children}
          </span>
        );
      })}
    </div>
  );
}

interface CardState extends CitationPreviewData {
  top: number;
  left: number;
  width: number;
  above: boolean;
}

export interface CitationPreviewLayerProps {
  /** Optional custom async/sync preview loader keyed by `data-cite`. */
  loadPreview?: (citeKey: string, anchor: HTMLElement) => Promise<CitationPreviewData | null> | CitationPreviewData | null;
  /** Optional pre-populated lookup table keyed by `data-cite`. */
  previewsByCite?: Readonly<Record<string, Partial<CitationPreviewData>>>;
  /** Delay before showing on hover/focus (ms). */
  showDelayMs?: number;
  /** Grace window before hiding when pointer leaves anchor (ms). */
  hideGraceMs?: number;
}

function previewFromElement(
  citeKey: string,
  anchor: HTMLElement,
  previewsByCite?: Readonly<Record<string, Partial<CitationPreviewData>>>,
): CitationPreviewData | null {
  const fromMap = previewsByCite?.[citeKey];
  const heading = fromMap?.heading ?? anchor.getAttribute('data-cite-label') ?? null;
  const rawSnippet = fromMap?.snippet ?? anchor.getAttribute('data-cite-snippet') ?? null;
  const snippet = buildPreviewSnippet(rawSnippet);
  const effectiveDate = fromMap?.effectiveDate ?? anchor.getAttribute('data-cite-effective') ?? null;
  const kind = fromMap?.kind ?? anchor.getAttribute('data-cite-kind') ?? null;
  const href = sanitizeCitationHref(fromMap?.href ?? anchor.getAttribute('href'));
  if (!heading && !snippet) return null;
  return {citeKey, href, heading, snippet, effectiveDate, kind};
}

function attachDescribedBy(anchor: HTMLElement, tooltipId: string): void {
  const existing = (anchor.getAttribute('aria-describedby') ?? '').split(/\s+/).filter(Boolean);
  if (!existing.includes(tooltipId)) {
    existing.push(tooltipId);
    anchor.setAttribute('aria-describedby', existing.join(' '));
  }
}

function detachDescribedBy(anchor: HTMLElement | null, tooltipId: string): void {
  if (!anchor) return;
  const remaining = (anchor.getAttribute('aria-describedby') ?? '')
    .split(/\s+/)
    .filter(token => token && token !== tooltipId);
  if (remaining.length > 0) {
    anchor.setAttribute('aria-describedby', remaining.join(' '));
  } else {
    anchor.removeAttribute('aria-describedby');
  }
}

/**
 * Single event-delegating WAI-ARIA non-interactive `role="tooltip"` preview
 * card for any `a[data-cite]` link on the page. Navigation stays on the
 * citation `<a>` trigger itself so keyboard Tab traversal never traps focus;
 * links trigger and tooltip via `aria-describedby` and guards async preview
 * loads by both anchor identity and monotonic request generation.
 */
function getAnchorRenditionKey(citeKey: string, anchor: HTMLElement): string {
  return [
    citeKey,
    anchor.getAttribute('href') ?? '',
    anchor.getAttribute('data-cite-sha256') ?? '',
    anchor.getAttribute('data-cite-label') ?? '',
    anchor.getAttribute('data-cite-snippet') ?? '',
    anchor.getAttribute('data-cite-effective') ?? '',
    anchor.getAttribute('data-cite-kind') ?? '',
    anchor.textContent ?? '',
  ].join('\u0000');
}

export function CitationPreviewLayer({
  loadPreview,
  previewsByCite,
  showDelayMs = SHOW_DELAY_MS,
  hideGraceMs = HIDE_GRACE_MS,
}: CitationPreviewLayerProps) {
  const tooltipId = useId();
  const [card, setCard] = useState<CardState | null>(null);
  const anchorCacheRef = useRef(new WeakMap<HTMLElement, Map<string, CitationPreviewData | null>>());
  const anchorInFlightRef = useRef(new WeakMap<HTMLElement, Map<string, Promise<CitationPreviewData | null>>>());
  const showTimerRef = useRef<number | null>(null);
  const hideTimerRef = useRef<number | null>(null);
  const activeAnchorRef = useRef<HTMLElement | null>(null);
  const describedAnchorRef = useRef<HTMLElement | null>(null);
  const activeRenditionRef = useRef<string | null>(null);
  const cardRef = useRef<HTMLDivElement | null>(null);
  const requestGenRef = useRef(0);

  useEffect(() => {
    anchorCacheRef.current = new WeakMap();
    anchorInFlightRef.current = new WeakMap();
  }, [loadPreview, previewsByCite]);

  useEffect(() => {
    if (typeof document === 'undefined' || typeof window === 'undefined') return;

    const clearTimers = () => {
      if (showTimerRef.current !== null) window.clearTimeout(showTimerRef.current);
      if (hideTimerRef.current !== null) window.clearTimeout(hideTimerRef.current);
      showTimerRef.current = null;
      hideTimerRef.current = null;
    };

    const closeCard = () => {
      detachDescribedBy(describedAnchorRef.current, tooltipId);
      describedAnchorRef.current = null;
      activeRenditionRef.current = null;
      setCard(null);
    };

    const getCacheFor = (anchor: HTMLElement): Map<string, CitationPreviewData | null> => {
      let map = anchorCacheRef.current.get(anchor);
      if (!map) {
        map = new Map();
        anchorCacheRef.current.set(anchor, map);
      }
      return map;
    };

    const getInFlightFor = (anchor: HTMLElement): Map<string, Promise<CitationPreviewData | null>> => {
      let map = anchorInFlightRef.current.get(anchor);
      if (!map) {
        map = new Map();
        anchorInFlightRef.current.set(anchor, map);
      }
      return map;
    };

    const resolvePreview = async (
      citeKey: string,
      anchor: HTMLElement,
      renditionKey: string,
    ): Promise<CitationPreviewData | null> => {
      // Cache and in-flight state are isolated per (anchor, renditionKey) via WeakMap
      // so neither distinct anchors nor same-anchor rendition changes cross-pollinate preview content.
      if (!loadPreview) {
        return previewFromElement(citeKey, anchor, previewsByCite);
      }
      const cache = getCacheFor(anchor);
      const inFlight = getInFlightFor(anchor);
      if (cache.has(renditionKey)) {
        const cached = cache.get(renditionKey) ?? null;
        return cached ?? previewFromElement(citeKey, anchor, previewsByCite);
      }
      const pending = inFlight.get(renditionKey);
      if (pending) {
        const awaited = await pending;
        return awaited ?? previewFromElement(citeKey, anchor, previewsByCite);
      }

      const task = (async (): Promise<CitationPreviewData | null> => {
        try {
          const loaded = await loadPreview(citeKey, anchor);
          const sanitized = loaded
            ? {
                citeKey: loaded.citeKey || citeKey,
                href: sanitizeCitationHref(loaded.href),
                heading: loaded.heading ?? null,
                snippet: buildPreviewSnippet(loaded.snippet),
                effectiveDate: loaded.effectiveDate ?? null,
                kind: loaded.kind ?? null,
              }
            : null;
          cache.set(renditionKey, sanitized);
          return sanitized;
        } catch {
          return null;
        } finally {
          inFlight.delete(renditionKey);
        }
      })();

      inFlight.set(renditionKey, task);
      const awaited = await task;
      return awaited ?? previewFromElement(citeKey, anchor, previewsByCite);
    };

    const scheduleOpen = (anchor: HTMLElement) => {
      const citeKey = anchor.getAttribute('data-cite');
      if (!citeKey) return;
      clearTimers();
      if (describedAnchorRef.current && describedAnchorRef.current !== anchor) {
        detachDescribedBy(describedAnchorRef.current, tooltipId);
        describedAnchorRef.current = null;
      }
      activeAnchorRef.current = anchor;
      const expectedRendition = getAnchorRenditionKey(citeKey, anchor);
      const gen = ++requestGenRef.current;
      showTimerRef.current = window.setTimeout(async () => {
        const currentCite = anchor.getAttribute('data-cite') ?? '';
        if (
          requestGenRef.current !== gen
          || activeAnchorRef.current !== anchor
          || !anchor.isConnected
          || getAnchorRenditionKey(currentCite, anchor) !== expectedRendition
        ) {
          return;
        }
        const data = await resolvePreview(citeKey, anchor, expectedRendition);
        const settledCite = anchor.getAttribute('data-cite') ?? '';
        if (
          requestGenRef.current !== gen
          || activeAnchorRef.current !== anchor
          || !anchor.isConnected
          || getAnchorRenditionKey(settledCite, anchor) !== expectedRendition
        ) {
          return;
        }
        if (!data || (!data.heading && !data.snippet)) {
          closeCard();
          return;
        }
        const rect = anchor.getBoundingClientRect();
        const pos = computePreviewPosition(
          rect,
          {width: window.innerWidth || 1024, height: window.innerHeight || 768},
          DEFAULT_PREVIEW_CARD_WIDTH,
        );
        attachDescribedBy(anchor, tooltipId);
        describedAnchorRef.current = anchor;
        activeRenditionRef.current = expectedRendition;
        setCard({...data, ...pos});
      }, showDelayMs);
    };

    const isDomNode = (target: EventTarget | null | undefined): target is Node =>
      Boolean(target && typeof Node !== 'undefined' && target instanceof Node);

    const scheduleClose = (fromAnchor: HTMLElement | null, relatedTarget: EventTarget | null = null) => {
      if (isDomNode(relatedTarget) && cardRef.current?.contains(relatedTarget)) return;
      if (fromAnchor && activeAnchorRef.current && fromAnchor !== activeAnchorRef.current) return;
      clearTimers();
      requestGenRef.current += 1;
      activeAnchorRef.current = null;
      hideTimerRef.current = window.setTimeout(closeCard, hideGraceMs);
    };

    const onOver = (event: MouseEvent) => {
      const anchor = (event.target as Element | null)?.closest?.('a[data-cite]') as HTMLElement | null;
      if (anchor) scheduleOpen(anchor);
    };

    const onOut = (event: MouseEvent) => {
      const from = (event.target as Element | null)?.closest?.('a[data-cite]') as HTMLElement | null;
      const to = (event.relatedTarget as Element | null)?.closest?.('a[data-cite]') as HTMLElement | null;
      if (from && to !== from) scheduleClose(from, event.relatedTarget);
    };

    const onFocusIn = (event: FocusEvent) => {
      const anchor = (event.target as Element | null)?.closest?.('a[data-cite]') as HTMLElement | null;
      if (anchor) scheduleOpen(anchor);
    };

    const onFocusOut = (event: FocusEvent) => {
      const from = (event.target as Element | null)?.closest?.('a[data-cite]') as HTMLElement | null;
      if (from) {
        // Immediate clean close on Tab/blur away from trigger so focus moves unimpeded.
        clearTimers();
        requestGenRef.current += 1;
        activeAnchorRef.current = null;
        closeCard();
      }
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        clearTimers();
        requestGenRef.current += 1;
        activeAnchorRef.current = null;
        closeCard();
      }
    };

    document.addEventListener('mouseover', onOver);
    document.addEventListener('mouseout', onOut);
    document.addEventListener('focusin', onFocusIn);
    document.addEventListener('focusout', onFocusOut);
    document.addEventListener('keydown', onKeyDown);

    return () => {
      clearTimers();
      requestGenRef.current += 1;
      activeAnchorRef.current = null;
      activeRenditionRef.current = null;
      detachDescribedBy(describedAnchorRef.current, tooltipId);
      describedAnchorRef.current = null;
      document.removeEventListener('mouseover', onOver);
      document.removeEventListener('mouseout', onOut);
      document.removeEventListener('focusin', onFocusIn);
      document.removeEventListener('focusout', onFocusOut);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [loadPreview, previewsByCite, showDelayMs, hideGraceMs, tooltipId]);

  // F3: Immediately close any visible tooltip & strip aria-describedby if the reused
  // active anchor changes rendition attributes or text without firing mouseout/focusout.
  useEffect(() => {
    if (!card || typeof MutationObserver === 'undefined') return;
    const anchor = describedAnchorRef.current;
    const expectedRendition = activeRenditionRef.current;
    if (!anchor || expectedRendition === null) return;
    const invalidateIfChanged = () => {
      const currentCite = anchor.getAttribute('data-cite') ?? '';
      if (!anchor.isConnected || getAnchorRenditionKey(currentCite, anchor) !== expectedRendition) {
        if (showTimerRef.current !== null) {
          window.clearTimeout(showTimerRef.current);
          showTimerRef.current = null;
        }
        if (hideTimerRef.current !== null) {
          window.clearTimeout(hideTimerRef.current);
          hideTimerRef.current = null;
        }
        requestGenRef.current += 1;
        activeAnchorRef.current = null;
        activeRenditionRef.current = null;
        detachDescribedBy(anchor, tooltipId);
        if (describedAnchorRef.current === anchor) describedAnchorRef.current = null;
        setCard(null);
      }
    };
    invalidateIfChanged();
    const observer = new MutationObserver(invalidateIfChanged);
    observer.observe(anchor, {
      attributes: true,
      attributeFilter: [
        'data-cite',
        'href',
        'data-cite-sha256',
        'data-cite-label',
        'data-cite-snippet',
        'data-cite-effective',
        'data-cite-kind',
      ],
      characterData: true,
      childList: true,
      subtree: true,
    });
    return () => observer.disconnect();
  }, [card, tooltipId]);

  if (!card) return null;

  return (
    <div
      ref={cardRef}
      id={tooltipId}
      role="tooltip"
      data-citation-preview
      className="archive-citation-preview"
      style={{
        position: 'fixed',
        top: card.top,
        left: card.left,
        width: card.width,
        transform: card.above ? 'translateY(-100%)' : undefined,
      }}
      onMouseEnter={() => {
        if (hideTimerRef.current !== null) {
          window.clearTimeout(hideTimerRef.current);
          hideTimerRef.current = null;
        }
      }}
      onMouseLeave={event => {
        const into = event.relatedTarget;
        if (
          into
          && typeof Node !== 'undefined'
          && into instanceof Node
          && (activeAnchorRef.current?.contains(into) || describedAnchorRef.current?.contains(into))
        ) {
          return;
        }
        if (showTimerRef.current !== null) {
          window.clearTimeout(showTimerRef.current);
          showTimerRef.current = null;
        }
        if (hideTimerRef.current !== null) {
          window.clearTimeout(hideTimerRef.current);
          hideTimerRef.current = null;
        }
        requestGenRef.current += 1;
        activeAnchorRef.current = null;
        activeRenditionRef.current = null;
        detachDescribedBy(describedAnchorRef.current, tooltipId);
        describedAnchorRef.current = null;
        setCard(null);
      }}
    >
      <div className="archive-citation-preview-head">
        <span className="archive-citation-preview-key">
          {card.citeKey}
          {card.kind ? ` · ${card.kind}` : ''}
        </span>
      </div>
      {card.heading && <p className="archive-citation-preview-heading">{card.heading}</p>}
      {card.snippet && <p className="archive-citation-preview-snippet">{card.snippet}</p>}
      {card.effectiveDate && (
        <p className="archive-citation-preview-meta">Effective {card.effectiveDate}</p>
      )}
    </div>
  );
}
