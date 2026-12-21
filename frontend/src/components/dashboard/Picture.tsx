"use client";
import { useEffect, useRef, useState } from "react";
import { ImageOff } from "lucide-react";
import { authHeaders, BASE } from "@/lib/api";

type Frame = { path: string; src?: string; stamp?: string; failed?: boolean };
type Preview = { src?: string; stamp?: string; failed?: boolean; loading: boolean };

export function usePreview(path?: string, stamp?: string, paused = false, editor = false): Preview {
  const [frame, setFrame] = useState<Frame>();
  const request = useRef<(stamp?: string) => void>(undefined);
  const rel = (path || "").replace(/^\/api\/v1\//, "/");
  const valid = /^\/(cameras|analytics\/alerts)\/[a-zA-Z0-9._-]+\/snapshot$/.test(rel);

  useEffect(() => {
    if (!rel || !valid || paused) return;
    const controller = new AbortController();
    const { signal } = controller;
    let fetching = false;
    let next: { stamp?: string } | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;

    // Updating timestamps must not repeatedly cancel a slow JPEG download.
    // While one request runs, keep only the most recent pending timestamp.
    async function load(stamp?: string, retrying = false) {
      clearTimeout(retry);
      if (fetching) {
        next = { stamp };
        return;
      }
      fetching = true;
      let candidate: string | undefined;
      try {
        const download =
          typeof AbortSignal.any === "function"
            ? AbortSignal.any([signal, AbortSignal.timeout(20000)])
            : signal;
        const res = await fetch(BASE + rel, { headers: authHeaders(), signal: download, cache: "no-store" });
        if (signal.aborted) return;
        if ([401, 403, 404, 410].includes(res.status)) {
          setFrame({ path: rel, failed: true });
          return;
        }
        if (!res.ok || !res.headers.get("content-type")?.includes("image/jpeg")) throw Error();
        const blob = await res.blob();
        if (signal.aborted) return;
        candidate = URL.createObjectURL(blob);
        const preload = new Image();
        preload.src = candidate;
        await preload.decode();
        if (signal.aborted || (editor && next)) return;
        setFrame({ path: rel, src: candidate, stamp });
        candidate = undefined;
      } catch {
        if (signal.aborted) return;
        // A temporary network error may keep the previous frame of this camera
        // only, together with its original timestamp. Never reuse a denied URL.
        setFrame((old) =>
          old?.path === rel && old.src ? { ...old, failed: true } : { path: rel, failed: true },
        );
        if (!retrying && !next) retry = setTimeout(() => void load(stamp, true), 5000);
      } finally {
        if (candidate) URL.revokeObjectURL(candidate);
        fetching = false;
        if (next && !signal.aborted) {
          const queued = next;
          next = undefined;
          void load(queued.stamp);
        }
      }
    }
    request.current = load;
    return () => {
      controller.abort();
      clearTimeout(retry);
      request.current = undefined;
    };
  }, [rel, valid, paused, editor]);

  useEffect(() => {
    request.current?.(stamp);
  }, [rel, stamp, paused, editor]);
  const src = frame?.src;
  useEffect(
    () => () => {
      if (src) URL.revokeObjectURL(src);
    },
    [src],
  );
  const visible = valid && frame?.path === rel ? frame : undefined;
  return { ...visible, loading: !!valid && !visible };
}

export function usePicture(path?: string, stamp?: string) {
  // Keep the editor mounted while the next JPEG loads. Its onLoad handler
  // enables drawing only when the latest requested stamp has been decoded.
  const image = usePreview(path, stamp, false, true);
  return image.failed ? undefined : image.src;
}

export function PictureFrame({ image }: { image: Preview }) {
  if (image.src)
    return (
      <div
        role="img"
        aria-label={image.failed ? "Последний доступный снимок" : "Снимок"}
        className="still"
        style={{ backgroundImage: "url(" + image.src + ")" }}
      />
    );
  return (
    <div className="unseen" aria-busy={image.loading}>
      <ImageOff size={23} />
      <span>{image.loading ? "Загрузка…" : "Нет снимка"}</span>
    </div>
  );
}

export function Picture({ path, stamp }: { path?: string; stamp?: string }) {
  const image = usePreview(path, stamp);
  return <PictureFrame image={image} />;
}
