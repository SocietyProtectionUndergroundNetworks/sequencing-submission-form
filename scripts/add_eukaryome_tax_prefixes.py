import sys
import os

# Eukaryome's native .tax files list ranks positionally (Kingdom;Phylum;
# Clade;Order;Family;Genus;Species;), always contiguous from Kingdom down,
# with a trailing ";" even when some ranks are missing. lotus2/lotus3
# instead expects each rank to carry its own qiime-style prefix
# (k__/p__/c__/o__/f__/g__/s__), e.g. "k__Fungi;p__Mucoromycota;c__;...".
RANK_PREFIXES = ["k__", "p__", "c__", "o__", "f__", "g__", "s__"]


def add_prefixes(input_tax_file, output_tax_file):
    if not os.path.exists(input_tax_file):
        print(f"Error: Input file '{input_tax_file}' not found.")
        sys.exit(1)

    with open(input_tax_file, "r") as infile, open(
        output_tax_file, "w"
    ) as outfile:
        for line in infile:
            line = line.rstrip("\n")
            if not line:
                continue

            seq_id, _, taxonomy = line.partition("\t")
            if not taxonomy:
                print(
                    f"Warning: no taxonomy column found, skipping line: {line}",
                    file=sys.stderr,
                )
                continue

            ranks = (
                taxonomy.rstrip(";").split(";") if taxonomy.strip(";") else []
            )
            if len(ranks) > len(RANK_PREFIXES):
                print(
                    f"Warning: more ranks than expected ({len(ranks)}) for "
                    f"'{seq_id}', truncating extra ranks.",
                    file=sys.stderr,
                )
                ranks = ranks[: len(RANK_PREFIXES)]

            # "?" (not an empty string) marks an unclassified rank -- this
            # is lotus2's own convention for it (see
            # config/docker/lotus2/autoInstall.pl's `$tdesign[$i]."?"`),
            # also used throughout the existing SLV_138.1_SSU_NO_AMF.tax.
            prefixed = [
                RANK_PREFIXES[i] + (ranks[i] if i < len(ranks) else "?")
                for i in range(len(RANK_PREFIXES))
            ]
            outfile.write(seq_id + "\t" + ";".join(prefixed) + "\n")

    print(
        f"Successfully converted '{input_tax_file}' into '{output_tax_file}'."
    )


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(
            "Usage: python add_eukaryome_tax_prefixes.py "
            "<input_tax_file> <output_tax_file>"
        )
        print(
            "Example: python add_eukaryome_tax_prefixes.py "
            "mothur_EUK_SSU_v2.1.tax mothur_EUK_SSU_v2.1_lotus.tax"
        )
        sys.exit(1)

    add_prefixes(sys.argv[1], sys.argv[2])
