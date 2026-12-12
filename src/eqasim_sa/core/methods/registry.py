"""The sensitivity methods, in the order users read them.

Importing this module must not import ``campaign_folder`` or
``analysis_outputs``, even through ``run``, ``ledger`` or ``levels``: they will
take the method names from here. Nor may it import scipy or SALib, even through
``sensitivity``: the command line will read the names when it starts. A method
imports what depends on them in its functions.
"""

from collections.abc import Mapping
from types import MappingProxyType

from eqasim_sa.core.methods.canonical_morris import CanonicalMorris
from eqasim_sa.core.methods.discrete_oat import DiscreteOAT
from eqasim_sa.core.methods.grid import Grid
from eqasim_sa.core.methods.method import Method
from eqasim_sa.core.methods.sobol import Sobol

METHODS: Mapping[str, Method] = MappingProxyType(
    {
        method.name: method
        for method in (Grid(), DiscreteOAT(), Sobol(), CanonicalMorris())
    }
)
