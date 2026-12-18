#!/bin/bash
set -euo pipefail

domain="${1:-}"
document_root="${2:-}"
env="${3:-}"
sites_conf="/usr/local/apache2/conf/sites.conf"
export HTTP_FORCE_HTTPS="${HTTP_FORCE_HTTPS:-off}"
case "$HTTP_FORCE_HTTPS" in on|off) ;; *) echo 'HTTP_FORCE_HTTPS must be on or off' >&2; exit 1 ;; esac
PRODUCT_IMAGE_FALLBACK="${PRODUCT_IMAGE_FALLBACK:-off}"
case "$PRODUCT_IMAGE_FALLBACK" in on|off) ;; *) echo 'PRODUCT_IMAGE_FALLBACK must be on or off' >&2; exit 1 ;; esac
profile_conf="/usr/local/apache2/conf/profile/httpd.custom.conf"

# Apache serves plain HTTP only: nginx-proxy terminates TLS and owns the certificates.

# ── Validate required args ────────────────────────────────────────────────────
if [[ -z "$domain" ]]; then
  echo "[init] ERROR: domain argument is required" >&2
  exit 1
fi

# ── Effective project drop-ins: copy and render *.template ──────────────────────
sh /usr/local/bin/render-templates.sh \
  /usr/local/apache2/conf/project /usr/local/apache2/conf/project.r \
  /usr/local/apache2/conf/project.env /usr/local/apache2/conf/project.r.env

# ── Substitute domain placeholder ─────────────────────────────────────────────
sed -i "s/DOMAIN_VAR/${domain}/g" "$sites_conf"
echo "[init] Domain set to: ${domain}"

# ── Substitute document root (optional) ───────────────────────────────────────
if [[ -n "$document_root" && "$document_root" != "/" ]]; then
  # Strip any leading/trailing slashes for a clean sub-path
  document_root="${document_root#/}"
  document_root="${document_root%/}"
  sed -i "s#/var/www/html#/var/www/html/${document_root}#g" "$sites_conf"
  if [[ -f "$profile_conf" ]]; then
    sed -i "s#/var/www/html#/var/www/html/${document_root}#g" "$profile_conf"
  fi
  echo "[init] Document root set to: /var/www/html/${document_root}"
fi

# ── Export ENV_PROFILE for Apache <If> directives ────────────────────────────
if [[ -n "$env" ]]; then
  echo "SetEnv ENV_PROFILE ${env}" >> /usr/local/apache2/conf/httpd.conf
  export ENV_PROFILE="${env}"
  echo "[init] ENV_PROFILE set to: ${env}"
fi

# ── Product image fallback (PRODUCT_IMAGE_FALLBACK, the PrestaShop profile's img/p rules) ─────────────────
defines=()
if [[ "$PRODUCT_IMAGE_FALLBACK" == on ]]; then
  defines+=(-D SETUP_PRODUCT_IMAGE_FALLBACK)
  # The "no picture" images exist only for the shop's languages: en when it has them, else the language with the most.
  no_picture=en
  if ! compgen -G '/var/www/html/img/p/en-default-*.jpg' > /dev/null; then
    no_picture=$(find /var/www/html/img/p -maxdepth 1 -name '*-default-*.jpg' -printf '%f\n' 2>/dev/null \
      | sed 's/-default-.*//' | sort | uniq -c | sort -k1,1nr -k2 | awk 'NR == 1 {print $2}')
  fi
  export SETUP_NO_PICTURE_LANG="${no_picture:-en}"
  echo "[init] Product image fallback: on (img/p/${SETUP_NO_PICTURE_LANG}-default-<type>.jpg)"
  # The folders the media set leaves out (MEDIA_SET_EXCLUDE entries ending in /, * within one name): a missing
  # image there gets the shop's original "no picture" image, else 404, from Apache instead of the shop's index.php.
  # The folder itself is usually missing in the copy, so the rules match the URL in the vhost, not a <Directory>.
  read -r -a entries <<< "${MEDIA_SET_EXCLUDE:-}"
  folders=()
  for entry in "${entries[@]}"; do
    [[ "$entry" == */ && "$entry" =~ ^/?[A-Za-z0-9_.*/-]+$ ]] || continue
    entry="${entry#/}"; entry="${entry%/}"; entry="${entry//./\\.}"
    folders+=("${entry//\*/[^/]*}")
  done
  media_conf=/usr/local/apache2/conf/setup.vhost.d/media-set-fallback.conf
  if (( ${#folders[@]} )); then
    pattern="^/(?:$(IFS='|'; echo "${folders[*]}"))/.+\\.(?:jpe?g|png|gif|webp|avif|svg)$"
    printf '%s\n' \
      'RewriteCond %{DOCUMENT_ROOT}%{REQUEST_URI} !-f' \
      "RewriteCond %{DOCUMENT_ROOT}/img/p/${SETUP_NO_PICTURE_LANG}.jpg -f" \
      "RewriteRule \"${pattern}\" %{DOCUMENT_ROOT}/img/p/${SETUP_NO_PICTURE_LANG}.jpg [L]" \
      'RewriteCond %{DOCUMENT_ROOT}%{REQUEST_URI} !-f' \
      "RewriteRule \"${pattern}\" - [R=404,L]" > "$media_conf"
    echo "[init] Media set fallback: ${#folders[@]} excluded folder(s) answered from img/p/${SETUP_NO_PICTURE_LANG}.jpg"
  fi
fi

# ── Start Apache ──────────────────────────────────────────────────────────────
echo "[init] Starting Apache httpd..."
exec httpd-foreground "${defines[@]}"
