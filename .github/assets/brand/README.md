# Brand assets

`logo.png` is the source artwork (1254×1254, solid black ground). Everything else here is cut from it:

| File | Use |
| --- | --- |
| `logo-rounded.png` | 1024px rounded tile, transparent corners: README headers |
| `icon-{16,32,48,128,256,512}.png` | rounded tile at each size: extension icons, in-app brand marks |
| `favicon.ico` | 16/32/48 favicon |
| `apple-touch-icon.png` | 180px square (iOS rounds it) |

The apps keep their own copies, since each serves from its own root:
`apps/landing/assets/`, `apps/dashboard/src/app/` (`favicon.ico`, `icon.png`, `apple-icon.png`),
`apps/dashboard/public/logo-mark.png` and `apps/extension/icons/`.

Regenerate with ImageMagick after changing `logo.png`:

```sh
magick logo.png -resize 1024x1024 \( -size 1024x1024 xc:none -fill white \
  -draw "roundrectangle 0,0 1023,1023 230,230" \) -alpha off -compose CopyOpacity -composite logo-rounded.png
for s in 16 32 48 128 256 512; do magick logo-rounded.png -filter Lanczos -resize ${s}x${s} -strip PNG32:icon-$s.png; done
magick logo.png -resize 180x180 -strip apple-touch-icon.png
magick icon-16.png icon-32.png icon-48.png favicon.ico
```
