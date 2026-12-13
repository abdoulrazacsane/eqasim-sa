"""The sensitivity methods, in the order users read them.

The names of the methods come from here. Importing this module must therefore not
import ``campaign_folder`` or ``analysis_outputs``, which need them, even through
``run``, ``ledger`` or ``levels``. Nor may it import scipy or SALib, even through
``sensitivity``: the command line reads the names when it starts. A method imports
what depends on them in its functions.

``["grid"] in METHODS`` raises TypeError: check that a value read from a file is a
string before looking it up.
"""

from collections.abc import Mapping
from types import MappingProxyType

from eqasim_sa.core.methods.canonical_morris import CanonicalMorris
from eqasim_sa.core.methods.discrete_oat import DiscreteOAT
from eqasim_sa.core.methods.grid import Grid
from eqasim_sa.core.methods.method import Method
from eqasim_sa.core.methods.multiscramble_sobol import MultiScrambleSobol
from eqasim_sa.core.methods.sobol import Sobol

METHODS: Mapping[str, Method] = MappingProxyType(
    {
        method.name: method
        for method in (
            Grid(), DiscreteOAT(), Sobol(), CanonicalMorris(), MultiScrambleSobol()
        )
    }
)
