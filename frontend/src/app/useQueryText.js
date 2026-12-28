import { useEffect, useRef, useState } from "react";

import { useHrefWith, useNavigate, useRoute } from "./router";

/** How long a person has stopped typing before the list is asked again. */
const PAUSE = 200;

/**
 * What a person types to filter a list, kept in the address as `q` once they
 * pause, without an entry of its own to go back to. Returns `[text, setText,
 * q]`: the field's text, and the filter the list is read with.
 */
export function useQueryText() {
  const q = (useRoute().query.get("q") ?? "").trim();
  const hrefWith = useHrefWith();
  const navigate = useNavigate();
  const [text, setText] = useState(q);
  const sent = useRef(q);
  const trimmed = text.trim();

  // Another address (a link, the back button) says another filter; what was typed here is already in the field.
  useEffect(() => {
    if (q === sent.current) return;
    sent.current = q;
    setText(q);
  }, [q]);

  useEffect(() => {
    if (trimmed === sent.current) return undefined;
    const send = () => {
      sent.current = trimmed;
      navigate(hrefWith({ q: trimmed }), { keepPlace: true, replace: true });
    };
    const timer = setTimeout(send, trimmed ? PAUSE : 0);
    return () => clearTimeout(timer);
  }, [trimmed, hrefWith, navigate]);

  return [text, setText, q];
}
