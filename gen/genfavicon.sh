#!/usr/bin/env bash
# Regenerate gen/logo/favicon/ (a clean build) and the copies the website needs, under docs/src/: the favicon and
# the other icons a browser (or a phone's home screen) looks for. One master, favicon.svg: a solid slate rounded
# square holding the logo's interlocking "P" and "C" in white (the full mark, with the orange "L" and the green
# chevron, is too wide, and the wordmark's text unreadable, to shrink to a favicon; "PC" alone stays legible down
# to a tab-sized icon).
#
#   gen/logo/favicon/favicon.svg                 the vector master
#   gen/logo/favicon/favicon.ico                 16/32/48px in one file (the universal fallback)
#   gen/logo/favicon/favicon-{16x16,32x32}.png   the sizes most sites still link explicitly
#   gen/logo/favicon/apple-touch-icon.png        180px, opaque background (iOS does not render transparency)
#   gen/logo/favicon/android-chrome-{192x192,512x512}.png
#   gen/logo/favicon/site.webmanifest            names the two android-chrome icons, for "add to home screen"
#   gen/logo/favicon/safari-pinned-tab.svg       a monochrome (black-on-transparent) silhouette, Safari recolors it
#
# Copied on to where zensical's build picks them up or a browser looks for them by convention, since Zensical has
# no documented hook to add <link> tags for the rest (no custom_dir override was attempted: undocumented and
# fragile against a theme update):
#   docs/src/favicon.ico              root: the fallback every browser requests without any <link> tag
#   docs/src/apple-touch-icon.png     root: iOS/Safari requests this by convention, no <link> tag needed either
#   docs/src/assets/images/favicon.png   overrides the theme's own default (zensical's `favicon` setting)
#   docs/src/assets/images/logo.svg      the header logo (zensical's `logo` setting, set in zensical.toml)
# site.webmanifest and the android-chrome PNGs are generated (gen/logo/favicon/) but not copied anywhere: without
# a <link rel="manifest"> in <head>, which nothing here can add, a browser will not find them on its own.
#
# Needs rsvg-convert and ImageMagick (magick); not run by gen/genall.sh (this does not change with the code).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

directory="gen/logo/favicon"
background="#3D4652"

rm -rf "${directory}"
mkdir -p "${directory}"

# the "P" and "C" masks, cut from gen/genlogo.sh's 480x400 mark coordinate space, scaled and centered into a
# 64x64 square (translate(11.64,2.97) scale(0.1508)): the "L" and the chevron are left out, since "PC" alone is
# the part that still reads at a favicon's size.
glyph() {
	cat <<SVG
  <defs>
    <mask id="p-mask">
      <rect x="0" y="0" width="480" height="400" fill="black"/>
      <rect x="20" y="40" width="46" height="280" fill="white"/>
      <rect x="20" y="40" width="150" height="110" rx="55" fill="white"/>
      <rect x="64" y="70" width="96" height="50" rx="25" fill="black"/>
    </mask>
    <mask id="c-mask">
      <rect x="0" y="0" width="480" height="400" fill="black"/>
      <circle cx="165" cy="260" r="85" fill="white"/>
      <circle cx="165" cy="260" r="46" fill="black"/>
      <path d="M 165,260 L 266.42,232.83 L 200.91,161.33 Z" fill="black"/>
    </mask>
  </defs>
  <g transform="translate(11.64,2.97) scale(0.1508)">
    <rect width="480" height="400" fill="${1}" mask="url(#p-mask)"/>
    <rect width="480" height="400" fill="${1}" mask="url(#c-mask)"/>
  </g>
SVG
}

cat >"${directory}/favicon.svg" <<SVG
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect width="64" height="64" rx="14" fill="${background}"/>
$(glyph "#FFFFFF")
</svg>
SVG

# the Safari pinned-tab mask: the glyph alone, solid black, no background square (Safari supplies its own color)
cat >"${directory}/safari-pinned-tab.svg" <<SVG
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
$(glyph "#000000")
</svg>
SVG

svg="${directory}/favicon.svg"
rsvg-convert --width 16 --height 16 --output "${directory}/favicon-16x16.png" "${svg}"
rsvg-convert --width 32 --height 32 --output "${directory}/favicon-32x32.png" "${svg}"
rsvg-convert --width 48 --height 48 --output "${directory}/favicon-48x48.png" "${svg}"
rsvg-convert --width 180 --height 180 --output "${directory}/apple-touch-icon.png" "${svg}"
rsvg-convert --width 192 --height 192 --output "${directory}/android-chrome-192x192.png" "${svg}"
rsvg-convert --width 512 --height 512 --output "${directory}/android-chrome-512x512.png" "${svg}"
magick "${directory}/favicon-16x16.png" "${directory}/favicon-32x32.png" "${directory}/favicon-48x48.png" \
	"${directory}/favicon.ico"

cat >"${directory}/site.webmanifest" <<MANIFEST
{
  "name": "proxmox-cli",
  "short_name": "proxmox-cli",
  "icons": [
    { "src": "/android-chrome-192x192.png", "sizes": "192x192", "type": "image/png" },
    { "src": "/android-chrome-512x512.png", "sizes": "512x512", "type": "image/png" }
  ],
  "theme_color": "${background}",
  "background_color": "${background}",
  "display": "standalone"
}
MANIFEST

mkdir -p docs/src/assets/images
cp "${directory}/favicon.ico" docs/src/favicon.ico
cp "${directory}/apple-touch-icon.png" docs/src/apple-touch-icon.png
cp "${directory}/favicon-32x32.png" docs/src/assets/images/favicon.png
cp "${directory}/favicon.svg" docs/src/assets/images/logo.svg

echo "wrote ${directory}/ and copied favicon.ico, apple-touch-icon.png and assets/images/{favicon.png,logo.svg} into docs/src/" >&2
