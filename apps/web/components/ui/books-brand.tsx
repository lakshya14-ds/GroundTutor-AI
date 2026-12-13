import { cn } from "@/lib/utils";

export function BooksMark({ size = "sm", className }: { size?: "sm" | "lg"; className?: string }) {
  return (
    <span
      className={cn(
        "brand-icon",
        size === "lg" && "brand-icon-large",
        className,
      )}
      aria-hidden="true"
    >
      <svg viewBox="0 0 40 40" className={size === "lg" ? "size-8" : "size-5"} fill="none">
        <rect x="6" y="25" width="28" height="8" rx="2.5" fill="#636AE8" stroke="#14131A" strokeWidth="1.8" />
        <path d="M10.5 25v8" stroke="#14131A" strokeWidth="1.8" />
        <rect x="9" y="16" width="24" height="8" rx="2.5" fill="#8BB8F8" stroke="#14131A" strokeWidth="1.8" />
        <path d="M13 16v8" stroke="#14131A" strokeWidth="1.8" />
        <rect x="7.5" y="7.5" width="22" height="7.5" rx="2.2" fill="#FFFDF8" stroke="#14131A" strokeWidth="1.8" />
        <path d="M12 7.5v7.5" stroke="#14131A" strokeWidth="1.8" />
        <path d="M21 7.5v4.5l2-1.2 2 1.2V7.5" fill="#FDBA74" stroke="#14131A" strokeWidth="1.5" strokeLinejoin="round" />
      </svg>
    </span>
  );
}

export function HeroBooksIllustration() {
  return (
    <svg
      viewBox="0 0 420 230"
      className="h-auto w-full max-w-[390px] select-none"
      aria-hidden="true"
    >
      {/* Soft pastel sky/lavender arches behind the books */}
      <circle cx="88" cy="68" r="48" fill="#DEDBFA" opacity="0.85" />
      <circle cx="328" cy="112" r="62" fill="#B5C1FA" opacity="0.55" />
      <path
        d="M28 196C72 174 148 182 214 186C282 190 342 176 392 196"
        stroke="#8C97EC"
        strokeWidth="2.5"
        strokeLinecap="round"
        strokeDasharray="6 6"
        fill="none"
      />

      {/* Tiny 4-point sparkles inspired by reference 2 (flat vector) */}
      <path d="M72 36L75 43L82 46L75 49L72 56L69 49L62 46L69 43Z" fill="#FFFFFF" opacity="0.9" />
      <path d="M342 36L344 41L349 43L344 45L342 50L340 45L335 43L340 41Z" fill="#FFFFFF" opacity="0.9" />
      <circle cx="136" cy="34" r="3.5" fill="#FFFFFF" opacity="0.8" />
      <circle cx="300" cy="54" r="3" fill="#FFF2B2" />

      {/* Grounded desk base */}
      <ellipse cx="205" cy="192" rx="146" ry="12" fill="#A9B4F7" opacity="0.65" />

      {/* Bottom study volume (periwinkle indigo) */}
      <g transform="translate(86 142)">
        <rect x="0" y="0" width="232" height="38" rx="9" fill="#6F77EB" stroke="#14131A" strokeWidth="2.2" />
        <rect x="18" y="6" width="194" height="26" rx="5" fill="#FFFDF8" />
        <path d="M18 0h12v38H18z" fill="#5B63DA" stroke="#14131A" strokeWidth="2.2" />
        <path d="M44 15h146M44 22h116" stroke="#D8DDF8" strokeWidth="2" strokeLinecap="round" />
      </g>

      {/* Middle study volume (sky blue, slightly offset) */}
      <g transform="translate(102 104)">
        <rect x="0" y="0" width="206" height="36" rx="9" fill="#82B6F7" stroke="#14131A" strokeWidth="2.2" />
        <rect x="16" y="6" width="176" height="24" rx="5" fill="#FFFFFF" />
        <path d="M16 0h11v36H16z" fill="#639EEB" stroke="#14131A" strokeWidth="2.2" />
        {/* Warm apricot highlight bar */}
        <rect x="42" y="13" width="84" height="7" rx="3.5" fill="#FFE08A" />
      </g>

      {/* Top open notebook showing source passage + highlight */}
      <g transform="translate(114 34)">
        {/* Left & right covers */}
        <path
          d="M12 18C12 12 17 8 23 8H94V72H18C12 72 12 67 12 62V18Z"
          fill="#FFFDF9"
          stroke="#14131A"
          strokeWidth="2.2"
          strokeLinejoin="round"
        />
        <path
          d="M94 8H165C171 8 176 12 176 18V62C176 67 176 72 170 72H94V8Z"
          fill="#F9F9FE"
          stroke="#14131A"
          strokeWidth="2.2"
          strokeLinejoin="round"
        />
        {/* Highlighted lines on left page */}
        <path d="M26 23h50" stroke="#CBD2FA" strokeWidth="4" strokeLinecap="round" />
        <rect x="24" y="32" width="56" height="8" rx="3" fill="#FFE08A" />
        <path d="M26 48h44M26 57h36" stroke="#D9DCF8" strokeWidth="3.5" strokeLinecap="round" />
        {/* Check badge & lines on right page */}
        <path d="M108 23h50" stroke="#CBD2FA" strokeWidth="4" strokeLinecap="round" />
        <path d="M108 35h44M108 45h52" stroke="#D9DCF8" strokeWidth="3.5" strokeLinecap="round" />
        <circle cx="149" cy="56" r="10" fill="#D7EFE5" stroke="#14131A" strokeWidth="1.8" />
        <path d="m145 56 2.8 2.8 5.2-5.4" stroke="#136F44" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
        {/* Center spine bookmark */}
        <path d="M90 8v74l4-4 4 4V8" fill="#FDBA74" stroke="#14131A" strokeWidth="1.8" strokeLinejoin="round" />
      </g>

      {/* Small floating citation pill */}
      <g transform="translate(270 64)">
        <rect x="0" y="0" width="84" height="28" rx="14" fill="#FFFFFF" stroke="#14131A" strokeWidth="1.8" />
        <circle cx="15" cy="14" r="5" fill="#C4CCFA" />
        <text x="27" y="18" fill="#14131A" fontSize="11" fontWeight="600" fontFamily="ui-monospace, monospace">Page 3 ↗</text>
      </g>
    </svg>
  );
}
