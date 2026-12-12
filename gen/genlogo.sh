#!/usr/bin/env bash
# Regenerate gen/logo/ (a clean build: the directory is removed and rewritten every time): the proxmox-cli logo,
# an interlocking "P", "C" and "L" mark (P and C as open, overlapping letterforms in one slate color, L solid
# orange) with a green CLI prompt chevron and cursor trailing above the L, and "proxmox-cli" underneath ("proxmox"
# in the slate color, "-cli" in green).
#
# Two masters are written here as the single source: logo-light.svg (a darker slate, for a light background) and
# logo-dark.svg (a lighter slate, for a dark one; the orange and green accents are the same in both). Everything
# else is derived from them with rsvg-convert (PNG, PDF) and ImageMagick (WebP). The mark and the wordmark are a
# lockup, not a tailored icon, so there is no .ico here (see gen/genfavicon.sh for the square mark derived from
# it, cropped to the P/C/L/chevron part alone).
#   gen/logo/logo-{light,dark}.svg                        the vector masters
#   gen/logo/logo-{light,dark}-{320,640,1280,2560}.png    raster widths (transparent background)
#   gen/logo/logo-{light,dark}.pdf                        vector, for print
#   gen/logo/logo-{light,dark}.webp                       a 1280px-wide raster
#
# Needs rsvg-convert, ImageMagick (magick) and the Liberation Sans font (the wordmark); not run by gen/genall.sh
# (the logo does not change with the code).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

directory="gen/logo"
widths=(320 640 1280 2560)
# a 480x400 viewBox: PNG heights follow at the same aspect ratio (480:400 = 6:5)
height_for() { echo $(((${1} * 400 + 239) / 480)); }

rm -rf "${directory}"
mkdir -p "${directory}"

mark() {
	# $1: shape ink (the P and C letterforms), $2: text ink (the "proxmox" part of the wordmark); the orange L
	# and the green chevron, cursor and "-cli" stay fixed between variants
	cat <<SVG
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 400">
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
  <rect width="480" height="400" fill="${1}" mask="url(#p-mask)"/>
  <rect width="480" height="400" fill="${1}" mask="url(#c-mask)"/>
  <rect x="260" y="130" width="55" height="190" rx="6" fill="#F2701C"/>
  <rect x="260" y="265" width="150" height="55" rx="6" fill="#F2701C"/>
  <path d="M 345,55 L 405,100 L 345,145" fill="none" stroke="#4FAE7D" stroke-width="26"
        stroke-linecap="round" stroke-linejoin="round"/>
  <rect x="407" y="133" width="40" height="18" rx="9" fill="#4FAE7D"/>
  <text x="240" y="380" text-anchor="middle" font-family="Liberation Sans, Arial, sans-serif"
        font-weight="bold" font-size="54"><tspan fill="${2}">proxmox</tspan><tspan fill="#4FAE7D">-cli</tspan></text>
</svg>
SVG
}

mark "#3D4652" "#3D4652" >"${directory}/logo-light.svg" # darker slate: the logo for a light background
mark "#5B6472" "#8A93A3" >"${directory}/logo-dark.svg"  # lighter slate: the logo for a dark background

for variant in light dark; do
	svg="${directory}/logo-${variant}.svg"
	for width in "${widths[@]}"; do
		rsvg-convert --width "${width}" --height "$(height_for "${width}")" \
			--output "${directory}/logo-${variant}-${width}.png" "${svg}"
	done
	rsvg-convert --format pdf --output "${directory}/logo-${variant}.pdf" "${svg}"
	magick "${directory}/logo-${variant}-1280.png" "${directory}/logo-${variant}.webp"
	echo "wrote ${#widths[@]} PNG width(s), logo-${variant}.pdf and logo-${variant}.webp" >&2
done
