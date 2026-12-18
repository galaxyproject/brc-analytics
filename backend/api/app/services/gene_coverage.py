"""The genera and species the gene snapshot covers, from its assemblies' gene
counts and the catalog's taxa for them."""

from collections import defaultdict
from typing import Dict, List, Mapping, Optional

from app.models.genes import (
    GeneCoverage,
    GeneCoverageGenus,
    GeneCoverageSpecies,
    GeneSnapshotInfo,
)
from app.services.catalog_data import AssemblyTaxa, CatalogData


class MissingTaxa(Exception):
    """An assembly in the gene snapshot has no species in the catalog."""


class SpeciesInTwoGenera(Exception):
    """The catalog gives one species two genera across the snapshot's
    assemblies."""


def snapshot_taxa(
    genes_by_assembly: Mapping[str, int], catalog: CatalogData
) -> Dict[str, AssemblyTaxa]:
    """The catalog's genus and species of each of the snapshot's assemblies.

    Raises:
        MissingTaxa: naming the first assembly the catalog gives no species.
        SpeciesInTwoGenera: naming the first species given a second genus,
            or given no genus for one assembly and a genus for another.
    """
    taxa = catalog.taxa_by_accession(genes_by_assembly)
    genus_of_species: Dict[str, Optional[str]] = {}
    for accession in genes_by_assembly:
        if accession not in taxa:
            raise MissingTaxa(f"The catalog gives no species for {accession}")
        genus, species = taxa[accession]
        first = genus_of_species.setdefault(species, genus)
        if first != genus:
            raise SpeciesInTwoGenera(
                f"The catalog gives {species} two genera: "
                f"{first or 'none'} and {genus or 'none'}"
            )
    return taxa


def coverage(
    snapshot: GeneSnapshotInfo,
    genes_by_assembly: Mapping[str, int],
    taxa: Mapping[str, AssemblyTaxa],
) -> GeneCoverage:
    """Totals and per-genus and per-species counts, genera and species by name,
    from taxa for every assembly of genes_by_assembly (see snapshot_taxa). A
    species in no genus is listed and counted in no genus."""
    genus_of_species: Dict[str, Optional[str]] = {}
    species_assemblies: Dict[str, int] = defaultdict(int)
    species_genes: Dict[str, int] = defaultdict(int)
    for accession, gene_count in genes_by_assembly.items():
        genus, species = taxa[accession]
        genus_of_species[species] = genus
        species_assemblies[species] += 1
        species_genes[species] += gene_count
    species = [
        GeneCoverageSpecies(
            name=name,
            genus=genus,
            assembly_count=species_assemblies[name],
            gene_count=species_genes[name],
        )
        for name, genus in sorted(genus_of_species.items())
    ]
    species_of_genus: Dict[str, List[GeneCoverageSpecies]] = defaultdict(list)
    for entry in species:
        if entry.genus is not None:
            species_of_genus[entry.genus].append(entry)
    genera = [
        GeneCoverageGenus(
            name=genus,
            species_count=len(members),
            assembly_count=sum(m.assembly_count for m in members),
            gene_count=sum(m.gene_count for m in members),
        )
        for genus, members in sorted(species_of_genus.items())
    ]
    return GeneCoverage(
        snapshot=snapshot,
        assembly_count=len(genes_by_assembly),
        species_count=len(species),
        genus_count=len(genera),
        gene_count=sum(genes_by_assembly.values()),
        genera=genera,
        species=species,
    )


def limit_accessions(
    taxa: Mapping[str, AssemblyTaxa], genus: Optional[str], species: Optional[str]
) -> List[str]:
    """The accessions in taxa of the genus, or of the species, by exact name."""
    return sorted(
        accession
        for accession, assembly_taxa in taxa.items()
        if (genus is not None and assembly_taxa.genus == genus)
        or (species is not None and assembly_taxa.species == species)
    )
