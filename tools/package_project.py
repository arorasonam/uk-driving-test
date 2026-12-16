from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

root=Path(__file__).resolve().parents[1]
target=root/'dist'/'excel-driving-test-automation.zip'
target.parent.mkdir(exist_ok=True)
excluded={'.venv','data','results','__pycache__','.pytest_cache','dist','.git'}
with ZipFile(target,'w',ZIP_DEFLATED) as archive:
    for path in sorted(root.rglob('*')):
        if path.relative_to(root).as_posix() in {'config/service-account.json','config/telegram.json','config/proxy.json'}:
            continue
        if not path.is_file() or path.name=='.DS_Store' or any(part in excluded for part in path.relative_to(root).parts):
            continue
        archive.write(path,Path(root.name)/path.relative_to(root))
with ZipFile(target) as archive:
    assert archive.testzip() is None
print(target)
