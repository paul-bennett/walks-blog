# Pull-Based Hosting Setup (`<owner>/<blog-built>`)

Zero hosting credentials are stored on GitHub. GitHub Actions builds `live` and
`staging` on every push to `main` — plus an hourly check at `:01` UTC that skips
the build in a few seconds unless a future-dated post has become due (with a full
daily rebuild at 06:01 UTC) — and pushes incremental commits to your private
`<owner>/<blog-built>` repository. Your web host pulls changes via a read-only
deploy key.

## 0. Copy the example GitHub Actions workflow

Copy [`exampleSite/.github/workflows/deploy.yml`](../exampleSite/.github/workflows/deploy.yml)
into `.github/workflows/deploy.yml` in your content repository. It uses
`themes/walks-blog/tools/check_scheduled.py` on hourly cron runs to avoid
running Hugo when no scheduled post has gone live yet.

## 1. Create a write deploy key for GitHub Actions

On your local machine (or anywhere temporary):

```bash
ssh-keygen -t ed25519 -N "" -C "actions-push-blog-built" -f /tmp/actions_blog_built
```

1. In **`<owner>/<blog-built>`** → Settings → Deploy keys → **Add deploy key**:
   - Title: `GitHub Actions push`
   - Key: paste `/tmp/actions_blog_built.pub`
   - Tick **Allow write access**
2. In **`<owner>/<blog-content>`** → Settings → Secrets and variables → Actions → **Secrets**:
   - Name: `BUILT_REPO_DEPLOY_KEY`
   - Value: paste the private key `/tmp/actions_blog_built`
3. Repository **Variables** in `<owner>/<blog-content>` (Settings → Secrets and variables → Actions → Variables):
   - `BUILT_REPO` (required, e.g. `<owner>/<blog-built>`)
   - `STAGING_BASE_URL` (optional, e.g. `https://staging.example.org/`)
4. Delete the temporary files: `rm /tmp/actions_blog_built /tmp/actions_blog_built.pub`.

## 2. Create a read-only deploy key on your web host

SSH into your web host and run:

```bash
ssh-keygen -t ed25519 -N "" -C "host-pull-blog-built" -f ~/.ssh/id_blog_built_ro
cat ~/.ssh/id_blog_built_ro.pub
```

In **`<owner>/<blog-built>`** → Settings → Deploy keys → **Add deploy key**:
- Title: `Web host pull (read-only)`
- Key: paste `~/.ssh/id_blog_built_ro.pub`
- Leave **Allow write access** **UNCHECKED**.

Test SSH from the host (also adds `github.com` to `~/.ssh/known_hosts`):

```bash
ssh -T -i ~/.ssh/id_blog_built_ro git@github.com
```

## 3. Install `host-pull.sh` and cron job on your host

Copy `tools/host-pull.sh` to your host (e.g. `~/bin/host-pull.sh`), `chmod +x ~/bin/host-pull.sh`, and add a cron entry (`crontab -e`):

```cron
*/10 * * * * LIVE_DIR=/path/to/live STAGING_DIR=/path/to/staging ~/bin/host-pull.sh
```

When nothing has changed on GitHub, `git ls-remote` matches the saved commit SHA and the script exits immediately without cloning or syncing.

## 4. Password-protect the staging folder on Apache

`host-pull.sh` preserves `.htaccess` and `.htpasswd` in `STAGING_DIR` so your password protection is never overwritten by deploys. Store `.htpasswd` **outside** the web root so Apache can never serve it:

```bash
htpasswd -c ~/.staging.htpasswd admin
chmod 600 ~/.staging.htpasswd
```

And put this in `/path/to/staging/.htaccess` (enforcing HTTPS before Basic Auth, and disabling PHP/CGI execution on static folders):

```apache
RewriteEngine On
RewriteCond %{HTTPS} !=on
RewriteRule ^ https://%{HTTP_HOST}%{REQUEST_URI} [L,R=301]

AuthType Basic
AuthName "Blog Staging"
AuthUserFile /home/YOURUSER/.staging.htpasswd
Require valid-user

Header set X-Robots-Tag "noindex, nofollow"
RemoveHandler .php .phtml .cgi .pl
```

## 5. Recommended HTTP security headers for the live site (`.htaccess`)

Add these defensive headers to your live site's `static/.htaccess` (alongside any redirects and cache rules) to disable script execution on static folders and harden browser security:

```apache
Options -Indexes
RemoveHandler .php .phtml .cgi .pl

<IfModule mod_headers.c>
  Header always set X-Content-Type-Options "nosniff"
  Header always set Referrer-Policy "strict-origin-when-cross-origin"
  Header always set X-Frame-Options "SAMEORIGIN"
  Header always set Permissions-Policy "geolocation=(), camera=(), microphone=()"
</IfModule>
```

*(Once HTTPS is verified across your entire domain and subdomains, you can also add `Header always set Strict-Transport-Security "max-age=31536000; includeSubDomains"`.)*
