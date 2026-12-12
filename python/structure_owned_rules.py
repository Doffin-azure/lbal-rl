import argparse
import hashlib
import json
from pathlib import Path

import godot_parser
from gdtoolkit.parser import parser as gdscript_parser
from lark import Tree


def syntax_tree(node):
    if not isinstance(node, Tree):
        return str(node)
    return {'kind': str(node.data), 'line': getattr(node.meta, 'line', None),
            'children': [syntax_tree(child) for child in node.children]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--recovered', type=Path, required=True)
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    scripts = args.out / 'scripts'
    scripts.mkdir()
    gdscript_parser.disable_grammar_caching()
    manifest = {'schema': 1, 'tables': {}, 'scripts': [], 'scenes': []}
    for name in ('Symbols', 'Items', 'Essences', 'Fine Print'):
        path = args.data / f'{name} - JSON.json'
        contents = path.read_bytes()
        table = json.loads(contents)
        if not isinstance(table, dict) or not table:
            raise ValueError(f'Invalid table: {path}')
        manifest['tables'][name] = {
            'sha256': hashlib.sha256(contents).hexdigest(),
            'count': len(table), 'entries': table,
        }
    for path in sorted(args.recovered.glob('*.tscn')):
        scene = godot_parser.load(str(path))
        script_ids = []
        for section in scene.get_sections('sub_resource'):
            if section.header.get('type') != 'GDScript':
                continue
            source = section.get('script/source')
            if not isinstance(source, str) or not source.strip():
                raise ValueError(f'Missing script source: {path}')
            name = f'{path.stem}.{section.header["id"]}.gd'
            (scripts / name).write_text(source, encoding='utf-8')
            tree = gdscript_parser.parse(source, gather_metadata=True)
            (scripts / f'{name}.ast.json').write_text(json.dumps(syntax_tree(tree)), encoding='utf-8')
            functions = [{'name': str(function.children[0].children[0]),
                          'line': function.meta.line,
                          'calls': sorted({str(call.children[0]) for call in function.find_data('standalone_call')})}
                         for function in tree.find_data('func_def')]
            script_ids.append(name)
            manifest['scripts'].append({
                'file': name, 'scene': path.name,
                'sha256': hashlib.sha256(source.encode()).hexdigest(),
                'lines': len(source.splitlines()),
                'functions': functions,
            })
        manifest['scenes'].append({'file': path.name, 'scripts': script_ids,
                                  'nodes': len(scene.get_sections('node'))})
    if not manifest['scripts']:
        raise ValueError('No embedded game logic recovered')
    (args.out / 'rules.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'tables': {k: v['count'] for k, v in manifest['tables'].items()},
                      'scripts': len(manifest['scripts']), 'scenes': len(manifest['scenes']),
                      'functions': sum(len(entry['functions']) for entry in manifest['scripts'])}))


if __name__ == '__main__':
    main()
