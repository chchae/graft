"""Materialize byte-preserved standalone scientific helpers from package data."""
from importlib.resources import files


def write_helper(root_dir, filename):
    source = files('graft').joinpath('_native_templates', filename + '.txt')
    script_file = root_dir / filename
    script_file.write_text(source.read_text(encoding='utf-8'), encoding='utf-8')
    return script_file
