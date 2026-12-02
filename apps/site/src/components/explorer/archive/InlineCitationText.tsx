import {useEffect, useRef, useState} from 'react';
import type {MouseEvent as ReactMouseEvent} from 'react';
import {
  DEFAULT_PREVIEW_CARD_WIDTH,
  applyMarkRange,
  buildPreviewSnippet,
  computePreviewPosition,
  parseMarkParam,
  resolveCitationTarget,
  resolveMarkRange,
  sanitizeCitationHref,
  spliceInlineCitations,
  type CitationPreviewData,
  type InlineCitationRef,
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
  resolveHref?: (ref: InlineCitationRef) => string | null | undefined;
  onCitationClick?: (ref: InlineCitationRef, event: ReactMouseEvent<HTMLAnchorElement>) => void;
  reanchor?: boolean;
  className?: string;
}

function readWindowMarkParams(): {mark: string | null; markText: string | null} {
  if (typeof window === 'undefined') return {mark: null, markText: null};
  try {
    const params = new URLSearchParams(window.location.search);
    return {mark: params.get('mark'), markText: params.get('mt')};
  } catch {
    return {mark: null, markText: null};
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
  resolveHref,
  onCitationClick,
  reanchor = true,
  className,
}: InlineCitationTextProps) {
  const firstMarkRef = useRef<HTMLElement | null>(null);
  const windowParams = mark === undefined && markText === undefined ? readWindowMarkParams() : null;
  const rawMark = mark !== undefined ? mark : (windowParams?.mark ?? null);
  const rawMarkText = markText !== undefined ? markText : (windowParams?.markText ?? null);
  const parsedMark = parseMarkParam(rawMark);
  const resolvedMark = resolveMarkRange(parsedMark, rawMarkText, body);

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
  const segments = applyMarkRange(spliced, resolvedMark);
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

/**
 * Single event-delegating hover & keyboard-focus preview card for any
 * `a[data-cite]` link on the page, with caching, stale-hover protection,
 * Escape dismissal, and XSS-safe rendering.
 */
export function CitationPreviewLayer({
  loadPreview,
  previewsByCite,
  showDelayMs = SHOW_DELAY_MS,
  hideGraceMs = HIDE_GRACE_MS,
}: CitationPreviewLayerProps) {
  const [card, setCard] = useState<CardState | null>(null);
  const cacheRef = useRef(new Map<string, CitationPreviewData | null>());
  const inFlightRef = useRef(new Map<string, Promise<CitationPreviewData | null>>());
  const showTimerRef = useRef<number | null>(null);
  const hideTimerRef = useRef<number | null>(null);
  const activeKeyRef = useRef<string | null>(null);
  const cardRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    cacheRef.current.clear();
    inFlightRef.current.clear();
  }, [loadPreview, previewsByCite]);

  useEffect(() => {
    if (typeof document === 'undefined' || typeof window === 'undefined') return;

    const clearTimers = () => {
      if (showTimerRef.current !== null) window.clearTimeout(showTimerRef.current);
      if (hideTimerRef.current !== null) window.clearTimeout(hideTimerRef.current);
      showTimerRef.current = null;
      hideTimerRef.current = null;
    };

    const attachAnchorHref = (data: CitationPreviewData | null, anchor: HTMLElement): CitationPreviewData | null => {
      if (!data) return null;
      return data.href ? data : {...data, href: sanitizeCitationHref(anchor.getAttribute('href'))};
    };

    const resolvePreview = async (citeKey: string, anchor: HTMLElement): Promise<CitationPreviewData | null> => {
      // Trigger-specific attributes stay per-anchor; only async loadPreview results share the citeKey cache.
      if (!loadPreview) {
        return previewFromElement(citeKey, anchor, previewsByCite);
      }
      if (cacheRef.current.has(citeKey)) {
        const cached = cacheRef.current.get(citeKey) ?? null;
        return attachAnchorHref(cached, anchor) ?? previewFromElement(citeKey, anchor, previewsByCite);
      }
      const pending = inFlightRef.current.get(citeKey);
      if (pending) {
        const awaited = await pending;
        return attachAnchorHref(awaited, anchor) ?? previewFromElement(citeKey, anchor, previewsByCite);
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
          cacheRef.current.set(citeKey, sanitized);
          return sanitized;
        } catch {
          return null;
        } finally {
          inFlightRef.current.delete(citeKey);
        }
      })();

      inFlightRef.current.set(citeKey, task);
      const awaited = await task;
      return attachAnchorHref(awaited, anchor) ?? previewFromElement(citeKey, anchor, previewsByCite);
    };

    const scheduleOpen = (anchor: HTMLElement) => {
      const citeKey = anchor.getAttribute('data-cite');
      if (!citeKey) return;
      clearTimers();
      activeKeyRef.current = citeKey;
      showTimerRef.current = window.setTimeout(async () => {
        const data = await resolvePreview(citeKey, anchor);
        if (activeKeyRef.current !== citeKey) return;
        if (!data || (!data.heading && !data.snippet)) {
          setCard(null);
          return;
        }
        const rect = anchor.getBoundingClientRect();
        const pos = computePreviewPosition(
          rect,
          {width: window.innerWidth || 1024, height: window.innerHeight || 768},
          DEFAULT_PREVIEW_CARD_WIDTH,
        );
        setCard({...data, ...pos});
      }, showDelayMs);
    };

    const scheduleClose = (relatedTarget: EventTarget | null) => {
      const into = relatedTarget as Node | null;
      if (into && cardRef.current?.contains(into)) return;
      clearTimers();
      activeKeyRef.current = null;
      hideTimerRef.current = window.setTimeout(() => setCard(null), hideGraceMs);
    };

    const onOver = (event: MouseEvent) => {
      const anchor = (event.target as Element | null)?.closest?.('a[data-cite]') as HTMLElement | null;
      if (anchor) scheduleOpen(anchor);
    };

    const onOut = (event: MouseEvent) => {
      const from = (event.target as Element | null)?.closest?.('a[data-cite]');
      if (from) scheduleClose(event.relatedTarget);
    };

    const onFocusIn = (event: FocusEvent) => {
      const anchor = (event.target as Element | null)?.closest?.('a[data-cite]') as HTMLElement | null;
      if (anchor) scheduleOpen(anchor);
    };

    const onFocusOut = (event: FocusEvent) => {
      const from = (event.target as Element | null)?.closest?.('a[data-cite]');
      if (from) scheduleClose(event.relatedTarget);
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        clearTimers();
        activeKeyRef.current = null;
        setCard(null);
      }
    };

    document.addEventListener('mouseover', onOver);
    document.addEventListener('mouseout', onOut);
    document.addEventListener('focusin', onFocusIn);
    document.addEventListener('focusout', onFocusOut);
    document.addEventListener('keydown', onKeyDown);

    return () => {
      clearTimers();
      activeKeyRef.current = null;
      document.removeEventListener('mouseover', onOver);
      document.removeEventListener('mouseout', onOut);
      document.removeEventListener('focusin', onFocusIn);
      document.removeEventListener('focusout', onFocusOut);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [loadPreview, previewsByCite, showDelayMs, hideGraceMs]);

  if (!card) return null;

  const isExternal = Boolean(card.href && /^https?:\/\//i.test(card.href));

  return (
    <div
      ref={cardRef}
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
      onMouseLeave={() => {
        activeKeyRef.current = null;
        setCard(null);
      }}
      onBlur={event => {
        const next = event.relatedTarget as Node | null;
        if (next && cardRef.current?.contains(next)) return;
        activeKeyRef.current = null;
        setCard(null);
      }}
    >
      <div className="archive-citation-preview-head">
        <span className="archive-citation-preview-key">
          {card.citeKey}
          {card.kind ? ` · ${card.kind}` : ''}
        </span>
        {card.href && (
          <a
            href={card.href}
            className="archive-citation-preview-open"
            target={isExternal ? '_blank' : undefined}
            rel={isExternal ? 'noreferrer' : undefined}
          >
            Open →
          </a>
        )}
      </div>
      {card.heading && <p className="archive-citation-preview-heading">{card.heading}</p>}
      {card.snippet && <p className="archive-citation-preview-snippet">{card.snippet}</p>}
      {card.effectiveDate && (
        <p className="archive-citation-preview-meta">Effective {card.effectiveDate}</p>
      )}
    </div>
  );
}
