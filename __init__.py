"""Picard 3 port of the Picard 2 "Last.fm" plugin (Lalinsky, Wolfer)."""

import re

from picard.plugin3.api import OptionsPage, PluginApi
from picard.webservice import ratecontrol
from PyQt6 import QtWidgets

URL = 'https://ws.audioscrobbler.com/2.0/'
API_KEY = '0a210a4a6741f2ec8f27a791b9d5d971'  # key of the original plugin

TRANSLATE_TAGS = {
    'hip hop': 'Hip-Hop',
    'synth-pop': 'Synthpop',
    'electronica': 'Electronic',
}

DEFAULTS = {
    'use_track_tags': True,
    'use_artist_tags': True,
    'min_tag_usage': 90,
    'ignore_tags': 'seen live, favorites, /\\d+ of \\d+ stars/',
    'join_tags': '',
}

_cache = {}    # request -> [(tag, count)]
_pending = {}  # request -> [callbacks]


def parse_ignored(api, setting):
    result = []
    for tag in setting.lower().split(','):
        tag = tag.strip()
        if len(tag) > 1 and tag.startswith('/') and tag.endswith('/'):
            try:
                tag = re.compile(tag[1:-1])
            except re.error:
                api.logger.error('Invalid ignored tag: %s', tag)
        result.append(tag)
    return result


def is_ignored(patterns, tag):
    tag = tag.lower().strip()
    return any(p.match(tag) if hasattr(p, 'match') else p == tag for p in patterns)


def select_tags(api, raw):
    """Apply threshold, translation and ignore list (list is sorted by count)."""
    minimum = api.plugin_config['min_tag_usage']
    ignored = parse_ignored(api, api.plugin_config['ignore_tags'])
    tags = []
    for name, count in raw:
        if count < minimum:
            break
        name = TRANSLATE_TAGS.get(name, name)
        if not is_ignored(ignored, name):
            tags.append(name.title())
    return tags


def read_tags(data):
    tags = data.get('toptags', {}).get('tag', [])
    if isinstance(tags, dict):
        tags = [tags]
    return [(t['name'].strip(), int(t.get('count') or 0)) for t in tags]


def fetch(api, params, callback):
    key = tuple(sorted(params.items()))
    if key in _cache:
        callback(_cache[key])
        return
    if key in _pending:
        _pending[key].append(callback)
        return
    _pending[key] = [callback]

    def handler(data, reply, error):
        raw = []
        try:
            if error:
                api.logger.warning('Last.fm request failed: %s', params)
            else:
                raw = read_tags(data)
                _cache[key] = raw
        except Exception:
            api.logger.error('Unexpected Last.fm answer', exc_info=True)
        finally:
            for waiting in _pending.pop(key, []):
                waiting(raw)

    api.web_service.get_url(
        url=URL,
        handler=handler,
        unencoded_queryargs=dict(params, api_key=API_KEY, format='json'),
        parse_response_type='json',
        priority=True,
        important=True,
    )


def process_track(api, track, metadata, track_node, release_node=None):
    artist = metadata['artist']
    title = metadata['title']
    if not artist:
        return
    requests = []
    if title and api.plugin_config['use_track_tags']:
        requests.append({'method': 'track.getTopTags', 'artist': artist, 'track': title})
    if api.plugin_config['use_artist_tags']:
        requests.append({'method': 'artist.getTopTags', 'artist': artist})
    if not requests:
        return

    album = track.album
    task_id = 'track_%s' % track.id
    results = [None] * len(requests)
    api.add_album_task(album, task_id, 'Last.fm tags', timeout=30, blocking=True)

    def done(index, raw):
        results[index] = raw
        if any(r is None for r in results):
            return
        try:
            tags = []
            for raw_tags in results:
                tags += select_tags(api, raw_tags)
            tags = list(dict.fromkeys(tags))  # no duplicates, stable order
            if tags:
                join = api.plugin_config['join_tags']
                metadata['genre'] = join.join(tags) if join else tags
        finally:
            api.complete_album_task(album, task_id)

    for index, params in enumerate(requests):
        fetch(api, params, lambda raw, i=index: done(i, raw))


class LastfmOptionsPage(OptionsPage):
    NAME = 'lastfm_v3'
    TITLE = 'Last.fm'
    PARENT = 'plugins'

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QFormLayout(self)
        self.track = QtWidgets.QCheckBox('Use track tags')
        self.artist = QtWidgets.QCheckBox('Use artist tags')
        self.minimum = QtWidgets.QSpinBox()
        self.minimum.setRange(0, 100)
        self.minimum.setSuffix(' %')
        self.ignore = QtWidgets.QLineEdit()
        self.join = QtWidgets.QLineEdit()
        layout.addRow(self.track)
        layout.addRow(self.artist)
        layout.addRow('Minimal tag usage:', self.minimum)
        layout.addRow('Ignore tags:', self.ignore)
        layout.addRow('Join multiple tags with:', self.join)

    def load(self):
        config = self.api.plugin_config
        self.track.setChecked(config['use_track_tags'])
        self.artist.setChecked(config['use_artist_tags'])
        self.minimum.setValue(config['min_tag_usage'])
        self.ignore.setText(config['ignore_tags'])
        self.join.setText(config['join_tags'])

    def save(self):
        config = self.api.plugin_config
        config['use_track_tags'] = self.track.isChecked()
        config['use_artist_tags'] = self.artist.isChecked()
        config['min_tag_usage'] = self.minimum.value()
        config['ignore_tags'] = self.ignore.text()
        config['join_tags'] = self.join.text()


def enable(api: PluginApi):
    for name, default in DEFAULTS.items():
        api.plugin_config.register_option(name, default)
    ratecontrol.set_minimum_delay_for_url(URL, 200)  # Last.fm: max 5 requests/s
    api.register_track_metadata_processor(process_track)
    api.register_options_page(LastfmOptionsPage)
