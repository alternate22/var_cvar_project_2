import os
import logging

from var_cvar.database import get_common_variables

logger = logging.getLogger(__name__)


def main():
    _ = common_variables()


def common_variables(require_prices: bool = True):
    script_dir = os.path.dirname(os.path.abspath(__file__))
    data = get_common_variables(script_dir, require_prices=require_prices)
    transitory_dir = os.path.join(script_dir, "transitory")
    os.makedirs(transitory_dir, exist_ok=True)
    data["transitory_dir"] = transitory_dir
    return data


if __name__ == "__main__":
    main()
