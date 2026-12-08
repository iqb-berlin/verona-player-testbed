"""Include versioned Git metadata files such as .gitignore in the inventory."""
from commoncode import ignore
from scancode.cli import scancode

if __name__ == "__main__":
    ignore.ignores_VCS.clear()
    scancode()
