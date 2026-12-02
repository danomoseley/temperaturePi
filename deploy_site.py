#!/usr/bin/env python3
"""Fill in site/index.html from config['site'] and upload it to the S3 bucket.

    python3 deploy_site.py --preview   # uploads as preview.html, to check before replacing the page
    python3 deploy_site.py             # uploads as index.html
    python3 deploy_site.py --output x  # writes the page to file x instead of uploading

config['site'] (every key optional):
    'title':       page title (default: '<site_display_name> Temperature')
    'description': meta and link-preview description (omitted if not set)
    'url':         canonical URL for link previews (omitted if not set)
    'image':       link-preview image URL (omitted if not set)
    'timezone':    IANA zone for the chart times (default: the Pi's /etc/timezone, else UTC)
    'header_html': HTML above the charts: photo, video, links, an iframe... (trusted, inserted as is).
                   The page's .media class keeps an aspect ratio: <div class="media" style="padding-top:75%">
"""
import argparse
import html
import json
import os
import re

from config import config

DIR = os.path.dirname(os.path.realpath(__file__))
TEMPLATE = os.path.join(DIR, 'site', 'index.html')


def systemTimezone():
    try:
        with open('/etc/timezone') as f:
            return f.read().strip() or 'UTC'
    except OSError:
        return 'UTC'


def renderMeta(site):
    """Description and link-preview tags, only for the values the site sets."""
    title = site.get('title')
    tags = []
    if site.get('description'):
        tags.append('<meta name="description" content="%s">' % html.escape(site['description']))
    og = [('og:type', 'website'), ('og:url', site.get('url')), ('og:title', title),
          ('og:description', site.get('description')), ('og:image', site.get('image'))]
    if site.get('url') or site.get('image'):
        tags += ['<meta property="%s" content="%s">' % (k, html.escape(v)) for k, v in og if v]
        tags.append('<meta name="twitter:card" content="%s">' % ('summary_large_image' if site.get('image') else 'summary'))
        tags += ['<meta name="twitter:%s" content="%s">' % (k, html.escape(site[k]))
                 for k in ('title', 'description', 'image') if site.get(k)]
    return '\n'.join('  ' + t for t in tags)


def renderSite(template_text):
    site = dict(config.get('site', {}))
    site.setdefault('title', '%s Temperature' % config.get('site_display_name', 'temperaturePi'))
    values = {
        'title': html.escape(site['title']),
        'meta': renderMeta(site),
        'header': site.get('header_html', ''),
        'timezone_json': json.dumps(site.get('timezone') or systemTimezone()),
    }

    def fill(match):
        key = match.group(1)
        if key not in values:
            raise KeyError('unknown placeholder {{%s}} in template' % key)
        return values[key]

    return re.sub(r'\{\{(\w+)\}\}', fill, template_text)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--preview', action='store_true', help='upload as preview.html instead of index.html')
    parser.add_argument('--output', help='write the page to this file instead of uploading')
    args = parser.parse_args()

    with open(TEMPLATE) as f:
        page = renderSite(f.read())

    if args.output:
        with open(args.output, 'w') as f:
            f.write(page)
        print('wrote %s' % args.output)
        return

    import boto3
    from export_data import s3Prefix
    key = s3Prefix() + ('preview.html' if args.preview else 'index.html')
    boto3.client('s3').put_object(Bucket=config['s3_bucket'], Key=key, Body=page.encode(),
                                  ContentType='text/html; charset=utf-8', CacheControl='max-age=300')
    print('uploaded %s to %s' % (key, config['s3_bucket']))


if __name__ == '__main__':
    main()
