"""Package exactly the portable science modules; never runtime survey data."""
import ast
import hashlib


def sources(root):
    parsed=ast.parse((root/'engine.py').read_text())
    names=next(ast.literal_eval(node.value) for node in parsed.body if isinstance(node,ast.Assign) and
               any(isinstance(target,ast.Name) and target.id=='SOURCES' for target in node.targets))
    paths=[root/name for name in names]+list((root/'vendor').rglob('*.py'))
    scientific={path.relative_to(root).as_posix():path.read_bytes() for path in sorted(paths)}
    digest=hashlib.sha256()
    for name,content in scientific.items():digest.update(name.encode()+b'\0'+content+b'\0')
    files={**scientific,'__init__.py':(root/'__init__.py').read_bytes()}
    for name in ('LICENSE.txt','provenance.json','star_colors.csv'):
        path=root/'vendor/pandoramoon'/name;files[path.relative_to(root).as_posix()]=path.read_bytes()
    return files,digest.hexdigest()
