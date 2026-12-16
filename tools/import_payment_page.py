"""Import the saved card-details page for local display only; remove captured data/scripts."""
from pathlib import Path
import re
import sys
from import_snapshot import Tree, sanitize

ROOT=Path(__file__).resolve().parents[1]


def main(source):
    source=Path(source)
    tree=Tree(source.read_text(encoding='utf-8')).root
    private_values=[node.text() for node in tree.walk('dd')]
    private_values += [node.attrs.get('value','') for node in tree.walk('input')
                       if node.attrs.get('type')=='hidden' and len(node.attrs.get('value',''))>12]
    sanitize(tree,private_values)
    for node in tree.walk():
        if (node.tag=='input' and node.attrs.get('type') in ('submit','button')) or node.tag=='button':
            node.attrs['disabled']=None
        if node.tag=='form':
            node.attrs.update(action='#',method='get',autocomplete='off')
        if node.tag=='input':
            node.attrs['autocomplete']='off'
        for key in ('href','src'):
            value=node.attrs.get(key,'')
            if value.startswith('./Card details_files/'):
                name=value.rsplit('/',1)[-1]
                node.attrs[key]='/payment-assets/'+name if name.endswith('.css') else '#'
    html='<!doctype html>\n'+tree.render()
    html=html.replace('</body>','<script src="/payment-fixture.js" defer></script></body>')
    assert 'id="payment-card-number"' in html
    assert not any(value and len(value)>12 and value in html for value in private_values)
    target=ROOT/'fixtures/pages'
    assets=target/'payment-assets'
    assets.mkdir(parents=True,exist_ok=True)
    for file in source.with_name(source.stem+'_files').glob('*.css'):
        css=file.read_text(encoding='utf-8')
        css=re.sub(r'url\(\s*[\"\x27]?(?:https?:)?//[^)]*\)',"url('')",css,flags=re.I)
        (assets/file.name).write_text(css,encoding='utf-8')
    (target/'payment.html').write_text(html,encoding='utf-8')
    print('Imported sanitized card-details page and local CSS. Captured summaries, values, scripts and payment actions removed.')


if __name__=='__main__':
    main(sys.argv[1])
