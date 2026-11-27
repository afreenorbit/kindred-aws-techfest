"use client";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";

/** The last segment of the current address (/case/P-0154 -> "P-0154"), read in the browser after the page mounts.
 *  The site is a static export, so one prebuilt page answers for every id; "_" is that page's own placeholder. */
export function useRouteParam(): string | null {
  const pathname = usePathname();
  const [value, setValue] = useState<string | null>(null);
  useEffect(() => {
    const seg = window.location.pathname.replace(/\/+$/, "").split("/").pop() ?? "";
    const v = seg.replace(/\.html$/, "");
    setValue(v && v !== "_" ? decodeURIComponent(v) : null);
  }, [pathname]);
  return value;
}
