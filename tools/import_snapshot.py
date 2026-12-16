"""Import only sanitized local pages/assets. Never execute source scripts or copy payment data."""
from html import escape
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from zipfile import ZipFile
from urllib.parse import unquote
import hashlib
import json
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
PAGES = {
    'index.html': 'start.html', 'Type of test.html': 'type.html',
    'Driver and Vehicle Standards Agency.html': 'declaration.html',
    'Licence details.html': 'licence.html', 'Test date.html': 'date-guidance.html',
    'Test date1.html': 'preferred-date.html', 'Test centre.html': 'centres.html',
    'Test centre1.html': 'centres-chelmsford.html', 'Test centre2.html': 'centres-nearby.html',
    'Test centre3.html': 'centres-more.html',
    'Test date _ time — choose alternate centre.html': 'unavailable.html',
    'Test date _ time — test times available.html': 'available.html',
    'Your details.html': 'candidate.html',
}
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}


def canonical(name):
    try:
        return name.encode('cp437').decode('utf-8')
    except (UnicodeError, LookupError):
        return name


class Node:
    def __init__(self, tag='root', attrs=(), parent=None):
        self.tag, self.attrs, self.parent, self.children = tag, dict(attrs), parent, []

    def walk(self, tag=None):
        for item in self.children:
            if isinstance(item, Node):
                if tag is None or item.tag == tag:
                    yield item
                yield from item.walk(tag)

    def text(self):
        return ' '.join(' '.join(x.text() if isinstance(x, Node) else x for x in self.children).split())

    def render(self):
        content = ''.join(x.render() if isinstance(x, Node) else (x if self.tag == 'style' else escape(x)) for x in self.children)
        if self.tag == 'root':
            return content
        attrs = ''.join(' ' + key + ('' if value is None else '="' + escape(str(value), quote=True) + '"') for key, value in self.attrs.items() if re.fullmatch('[A-Za-z_:][A-Za-z0-9_.:-]*', key))
        return f'<{self.tag}{attrs}>' + ('' if self.tag in VOID else content + f'</{self.tag}>')


class Tree(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.root = Node()
        self.current = self.root
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.current)
        self.current.children.append(node)
        if tag not in VOID:
            self.current = node

    def handle_endtag(self, tag):
        node = self.current
        while node.parent and node.tag != tag:
            node = node.parent
        if node.parent:
            self.current = node.parent

    def handle_data(self, data):
        self.current.children.append(data)


def sanitize(tree, private_values):
    for node in list(tree.walk()):
        if node.tag in ['script', 'iframe', 'object', 'embed', 'noscript', 'base'] or 'underlay-wrapper' in node.attrs.get('class', ''):
            if node in node.parent.children:
                node.parent.children.remove(node)
            continue
        if node.tag == 'meta' and not (node.attrs.get('charset') or node.attrs.get('name') == 'viewport' or node.attrs.get('http-equiv', '').lower() == 'content-type'):
            node.parent.children.remove(node)
            continue
        for key in list(node.attrs):
            if key.startswith('on') or key in ['integrity', 'nonce', 'action', 'formaction', 'selected', 'checked']:
                del node.attrs[key]
        if node.tag == 'form':
            node.attrs.update(action='#', method='get')
        if node.tag == 'textarea':
            node.children = []
        if node.tag == 'input' and node.attrs.get('type') not in ['radio', 'checkbox', 'submit', 'button']:
            node.attrs['value'] = ''
        if node.tag == 'input' and node.attrs.get('type') == 'hidden':
            node.attrs['value'] = ''
        for attr in ['src', 'href']:
            value = node.attrs.get(attr, '')
            if not value:
                continue
            if re.match(r'^(https?:)?//|^javascript:', value, re.I):
                node.attrs[attr] = '#'
            elif attr == 'href' and node.tag == 'a':
                node.attrs[attr] = '#'
        if node.attrs.get('id') == 'cookie-banner':
            node.attrs['hidden'] = None
        if node.tag == 'dd':
            # Captured licence/summary text is never copied into distributed fixtures.
            node.children = ['Local test']
        for index, child in enumerate(node.children):
            if isinstance(child, str) and node.tag != 'style':
                for value in private_values:
                    if value and len(value) >= 3:
                        child = child.replace(value, '[cleared]')
                node.children[index] = child
    return tree


def main(archive):
    target = ROOT / 'fixtures' / 'pages'
    target.mkdir(parents=True, exist_ok=True)
    source = Path(archive)
    metadata = {'source_archive_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                'source': source.name, 'mode': 'sanitized saved-page fixtures', 'centres': {}, 'slots': []}
    with ZipFile(source) as zipped:
        if sum(i.file_size for i in zipped.infolist()) > 100 * 1024 * 1024:
            raise ValueError('Archive too large')
        names = {canonical(n): n for n in zipped.namelist() if n.startswith('driving-test-flow/dist/')}
        documents = {}
        private_values = set()
        for old, new in PAGES.items():
            name = 'driving-test-flow/dist/' + old
            tree = Tree(zipped.read(names[name]).decode('utf-8', 'replace')).root
            documents[new] = tree
            for field in tree.walk('input'):
                if field.attrs.get('type') in ['text', 'email', 'tel']:
                    private_values.add(field.attrs.get('value', ''))
        for name, tree in documents.items():
            if name.startswith('centres-'):
                for heading in tree.walk('h4'):
                    link = heading
                    while link.parent and link.tag != 'a':
                        link = link.parent
                    code = link.attrs.get('id', '').removeprefix('centre-name-')
                    if code.isdigit():
                        metadata['centres'][code] = {'name': heading.text(), 'captured_calendar': code == '100'}
            if name == 'available.html':
                for field in tree.walk('input'):
                    if field.attrs.get('name') == 'slotTime':
                        metadata['slots'].append({'centre_code': '100', 'epoch_ms': field.attrs['value'], 'label': field.attrs.get('data-datetime-label', '')})
            sanitize(tree, private_values)
            html = '<!doctype html>\n' + tree.render()
            html = html.replace('</body>', '<script src="/fixture-data.js"></script><script src="/fixture.js" defer></script></body>')
            (target / name).write_text(html, encoding='utf-8')
        # Only local style/image/font files. Exclude original scripts, browser/security resources and payment HTML.
        for canonical_name, original in names.items():
            relative = PurePosixPath(canonical_name).relative_to('driving-test-flow/dist')
            if '..' in relative.parts or relative.suffix.lower() not in ['.css', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.woff', '.woff2', '.ttf']:
                continue
            if any('Card details' in part for part in relative.parts):
                continue
            destination = target.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(zipped.read(original))
    (ROOT / 'fixtures' / 'metadata.json').write_text(json.dumps(metadata, indent=2))
    (target / 'fixture-data.js').write_text('window.CAPTURED_CENTRES=' + json.dumps(metadata['centres']) + ';\n')
    print(f'Imported {len(documents)} sanitized pages, {len(metadata["centres"])} centre records and {len(metadata["slots"])} captured appointment(s).')


if __name__ == '__main__':
    main(sys.argv[1])
