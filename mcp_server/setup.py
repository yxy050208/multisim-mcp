"""Ship the editable examples in both distribution formats from their canonical sources."""
from pathlib import Path
from runpy import run_path
from shutil import copyfile

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist


ROOT = Path(__file__).resolve().parent
# PEP 517 build isolation does not install the project's runtime dependencies.
references = run_path(str(ROOT / "multisim_mcp/board_assets.py"))["packaged_references"]


def copy_reference(destination):
    for relative, source in references(ROOT.parent / "examples"):
        packaged = ROOT / "multisim_mcp" / relative
        target = Path(destination) / "multisim_mcp" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(packaged if packaged.is_file() else source, target)


class BuildWithReference(build_py):
    def run(self):
        super().run()
        copy_reference(self.build_lib)


class SourceWithReference(sdist):
    def make_release_tree(self, base_dir, files):
        super().make_release_tree(base_dir, files)
        copy_reference(base_dir)


setup(cmdclass={"build_py": BuildWithReference, "sdist": SourceWithReference})
