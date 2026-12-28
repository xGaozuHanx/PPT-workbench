import { useEffect } from "react";
import { useLocale } from "../store/localeStore";
import { translateZhToEn } from "./zhToEnDict";

const CJK_RE = /[\u4e00-\u9fff]/;
const TRANSLATABLE_ATTRS = ["placeholder", "title", "aria-label"] as const;
const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "CODE", "PRE", "TEXTAREA"]);

/**
 * Lightweight, reversible DOM i18n bridge.
 *
 * - In `zh` mode: zero overhead; restores all previously translated nodes cleanly.
 * - In `en` mode: translates visible UI text nodes and placeholder/title/aria-label
 *   attributes (including Portals and backend-supplied labels/descriptions), while
 *   skipping user inputs, code blocks, and any subtree marked with `data-no-i18n`.
 */
export function LocaleDomBridge() {
  const locale = useLocale();

  useEffect(() => {
    if (typeof document === "undefined" || !document.body) return;

    const origTextMap = new WeakMap<Text, string>();
    const trackedTexts = new Set<Text>();
    const origAttrMap = new WeakMap<Element, Map<string, string>>();
    const trackedElems = new Set<Element>();

    const isSkippedElement = (el: Element | null): boolean => {
      let cur: Element | null = el;
      while (cur) {
        if (SKIP_TAGS.has(cur.tagName)) return true;
        if (cur.hasAttribute("data-no-i18n")) return true;
        cur = cur.parentElement;
      }
      return false;
    };

    const translateTextNode = (node: Text): void => {
      const parent = node.parentElement;
      if (isSkippedElement(parent)) return;
      const curVal = node.nodeValue || "";
      if (!curVal || !CJK_RE.test(curVal)) return;

      const original = origTextMap.has(node) ? origTextMap.get(node)! : curVal;
      const translated = translateZhToEn(original);
      if (translated !== curVal) {
        if (!origTextMap.has(node)) {
          origTextMap.set(node, original);
          trackedTexts.add(node);
        }
        node.nodeValue = translated;
      }
    };

    const translateElementAttrs = (el: Element): void => {
      if (el.hasAttribute("data-no-i18n")) return;
      for (const attr of TRANSLATABLE_ATTRS) {
        const curVal = el.getAttribute(attr);
        if (!curVal || !CJK_RE.test(curVal)) continue;
        let map = origAttrMap.get(el);
        const original = map?.has(attr) ? map.get(attr)! : curVal;
        const translated = translateZhToEn(original);
        if (translated !== curVal) {
          if (!map) {
            map = new Map<string, string>();
            origAttrMap.set(el, map);
            trackedElems.add(el);
          }
          if (!map.has(attr)) {
            map.set(attr, original);
          }
          el.setAttribute(attr, translated);
        }
      }
    };

    const walkSubtree = (root: Node): void => {
      if (root.nodeType === Node.TEXT_NODE) {
        translateTextNode(root as Text);
        return;
      }
      if (root.nodeType !== Node.ELEMENT_NODE) return;
      const el = root as Element;
      if (el.hasAttribute("data-no-i18n")) return;
      translateElementAttrs(el);
      if (SKIP_TAGS.has(el.tagName)) return;

      const walker = document.createTreeWalker(el, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
      let current: Node | null = walker.nextNode();
      while (current) {
        if (current.nodeType === Node.TEXT_NODE) {
          translateTextNode(current as Text);
        } else if (current.nodeType === Node.ELEMENT_NODE) {
          translateElementAttrs(current as Element);
        }
        current = walker.nextNode();
      }
    };

    if (locale !== "en") {
      return;
    }

    let internalMutating = false;
    const applySafely = (fn: () => void) => {
      internalMutating = true;
      try {
        fn();
      } finally {
        internalMutating = false;
      }
    };

    applySafely(() => walkSubtree(document.body));

    const observer = new MutationObserver((mutations) => {
      if (internalMutating) return;
      applySafely(() => {
        for (const m of mutations) {
          if (m.type === "childList") {
            for (const added of m.addedNodes) {
              walkSubtree(added);
            }
          } else if (m.type === "characterData" && m.target.nodeType === Node.TEXT_NODE) {
            const tn = m.target as Text;
            const val = tn.nodeValue || "";
            if (CJK_RE.test(val)) {
              // React updated text node with new Chinese string -> update stored original
              origTextMap.set(tn, val);
              trackedTexts.add(tn);
              translateTextNode(tn);
            }
          } else if (m.type === "attributes" && m.target.nodeType === Node.ELEMENT_NODE) {
            const el = m.target as Element;
            const attr = m.attributeName;
            if (attr && (TRANSLATABLE_ATTRS as readonly string[]).includes(attr)) {
              const val = el.getAttribute(attr) || "";
              if (CJK_RE.test(val)) {
                let map = origAttrMap.get(el);
                if (!map) {
                  map = new Map<string, string>();
                  origAttrMap.set(el, map);
                  trackedElems.add(el);
                }
                map.set(attr, val);
                translateElementAttrs(el);
              }
            }
          }
        }
      });
    });

    observer.observe(document.body, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
      attributeFilter: [...TRANSLATABLE_ATTRS],
    });

    return () => {
      observer.disconnect();
      // Restore all translated text nodes & attributes cleanly when switching back to zh
      for (const tn of trackedTexts) {
        const orig = origTextMap.get(tn);
        if (orig !== undefined && tn.isConnected) {
          tn.nodeValue = orig;
        }
      }
      trackedTexts.clear();
      for (const el of trackedElems) {
        const map = origAttrMap.get(el);
        if (!map || !el.isConnected) continue;
        for (const [attr, orig] of map.entries()) {
          el.setAttribute(attr, orig);
        }
      }
      trackedElems.clear();
    };
  }, [locale]);

  return null;
}
