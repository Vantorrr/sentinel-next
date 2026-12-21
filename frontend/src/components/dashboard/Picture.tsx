"use client";
import { useEffect, useState } from "react";
import { ImageOff } from "lucide-react";
import { authHeaders, BASE } from "@/lib/api";

export function usePicture(path?: string, stamp?: string) {
  const [image, setImage] = useState<{ path: string; src: string }>();
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    const rel = path.replace(/^\/api\/v1\//, "/");
    if (!/^\/(cameras|analytics\/alerts)\/[a-zA-Z0-9._-]+\/snapshot$/.test(rel)) return;
    fetch(BASE + rel, { headers: authHeaders(), signal: controller.signal, cache: "no-store" })
      .then(async (res) => {
        if (!res.ok || !res.headers.get("content-type")?.includes("image/jpeg")) throw Error();
        const blob = await res.blob();
        if (!controller.signal.aborted) setImage({ path, src: URL.createObjectURL(blob) });
      })
      .catch(() => {
        if (!controller.signal.aborted) setImage(undefined);
      });
    return () => controller.abort();
  }, [path, stamp]);
  useEffect(
    () => () => {
      if (image) URL.revokeObjectURL(image.src);
    },
    [image],
  );
  return image && image.path === path ? image.src : undefined;
}
export function Picture({ sample, path, stamp }: { sample?: number; path?: string; stamp?: string }) {
  const src = usePicture(sample == null ? path : undefined, stamp);
  if (sample != null) return <div className={"sample sample" + sample} />;
  if (src)
    return (
      <div role="img" aria-label="Снимок" className="still" style={{ backgroundImage: `url(${src})` }} />
    );
  return (
    <div className="unseen">
      <ImageOff size={23} />
      <span>Нет снимка</span>
    </div>
  );
}
