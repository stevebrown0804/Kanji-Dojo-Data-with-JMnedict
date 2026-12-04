import argparse
from collections import defaultdict
from contextlib import closing
import gzip
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from xml.parsers import expat


BASE_VERSION = 15
DATABASE_VERSION = 17
BATCH_SIZE = 10_000
PROJECT_DIR = Path(__file__).resolve().parent
INPUT_DIR = PROJECT_DIR / "parser_data"
XML_LANGUAGE = "{http://www.w3.org/XML/1998/namespace}lang"
# The original export uses the midpoint of each JMdict priority range.
NAME_PRIORITIES = {"spec1": 658, "spec2": 2122}
READING_INFORMATION = {
    "ateji", "gikun", "io", "ik", "iK", "ok", "oK", "rk", "rK", "sk", "sK",
}


def open_xml(path):
    return gzip.open(path, "rb") if path.suffix.lower() == ".gz" else path.open("rb")


def read_entities(path):
    root = None
    entities = {}
    parser = expat.ParserCreate()

    def start_element(tag, attributes):
        nonlocal root
        if root is None:
            root = tag

    def entity_declaration(name, is_parameter, value, *unused):
        if not is_parameter and value is not None:
            entities[name] = value

    parser.StartElementHandler = start_element
    parser.EntityDeclHandler = entity_declaration
    with open_xml(path) as source:
        while root is None and (chunk := source.read(8192)):
            parser.Parse(chunk, False)
    if root != "JMnedict":
        raise ValueError("The names input must be a JMnedict XML file.")
    return entities


def values(element, tag):
    return [child.text for child in element.findall(tag) if child.text]


def required_text(element, tag):
    text = element.findtext(tag)
    if not text:
        raise ValueError(f"JMnedict element {element.tag} is missing {tag}.")
    return text


class NameImporter:
    def __init__(self, database, entities):
        self.database = database
        self.entity_codes = {description: code for code, description in entities.items()}
        self.existing_ids = {row[0] for row in database.execute("SELECT id FROM vocab_entry")}
        self.source_ids = set()
        self.added = 0
        self.retained = 0
        self.rows = defaultdict(list)
        self.last_element_ids = {
            kind: database.execute(
                f"SELECT coalesce(max(element_id), 0) FROM vocab_{kind}_element"
            ).fetchone()[0]
            for kind in ("kanji", "kana")
        }
        self.last_sense_id = database.execute(
            "SELECT coalesce(max(id), 0) FROM vocab_sense"
        ).fetchone()[0]
        database.executemany(
            "INSERT OR IGNORE INTO vocab_entity (name, explanation) VALUES (?, ?)",
            entities.items(),
        )

    def add_form(self, entry_id, element, kind):
        prefix = "ke" if kind == "kanji" else "re"
        spelling = required_text(element, "keb" if kind == "kanji" else "reb")
        priorities = values(element, f"{prefix}_pri")
        rank = min((NAME_PRIORITIES[p] for p in priorities if p in NAME_PRIORITIES), default=None)
        self.last_element_ids[kind] += 1
        element_id = self.last_element_ids[kind]
        form_key = (element_id, entry_id, spelling)
        if kind == "kana":
            no_kanji = int(element.find("re_nokanji") is not None)
            row = (*form_key, no_kanji, rank)
            for restriction in values(element, "re_restr"):
                self.rows["vocab_kana_restriction"].append((element_id, restriction))
        else:
            row = (*form_key, rank)
        self.rows[f"vocab_{kind}_element"].append(row)
        for priority in priorities:
            self.rows[f"vocab_{kind}_priority"].append((element_id, priority))
        for information in values(element, f"{prefix}_inf"):
            code = self.entity_codes.get(information, information)
            if code not in READING_INFORMATION:
                raise ValueError(f"Unsupported reading information {information!r} on entry {entry_id}.")
            self.rows[f"vocab_{kind}_information"].append((element_id, code))

    def add_sense(self, entry_id, translation):
        self.last_sense_id += 1
        sense_id = self.last_sense_id
        self.rows["vocab_sense"].append((sense_id, entry_id))
        for category in values(translation, "name_type"):
            self.rows["vocab_sense_miscellaneous"].append(
                (sense_id, self.entity_codes.get(category, category))
            )
        for reference in values(translation, "xref"):
            self.rows["vocab_sense_cross_reference"].append((sense_id, reference))
        for gloss in translation.findall("trans_det"):
            if gloss.text:
                self.rows["vocab_sense_gloss"].append(
                    (sense_id, gloss.text, gloss.get(XML_LANGUAGE), None)
                )

    def add_entry(self, entry):
        entry_id = int(required_text(entry, "ent_seq"))
        if entry_id in self.source_ids:
            raise ValueError(f"JMnedict contains entry {entry_id} more than once.")
        self.source_ids.add(entry_id)
        if entry_id in self.existing_ids:
            self.retained += 1
            return

        readings = entry.findall("r_ele")
        translations = entry.findall("trans")
        if not readings or not translations:
            raise ValueError(f"JMnedict entry {entry_id} is missing a reading or translation.")

        self.rows["vocab_entry"].append((entry_id,))
        self.rows["jmnedict_entry"].append((entry_id,))
        for element in entry.findall("k_ele"):
            self.add_form(entry_id, element, "kanji")
        for element in readings:
            self.add_form(entry_id, element, "kana")
        for translation in translations:
            self.add_sense(entry_id, translation)
        self.added += 1

        if self.added % BATCH_SIZE == 0:
            self.write_rows()

    def write_rows(self):
        # Write parent rows first. Child tables already deduplicate identical tags and glosses.
        parents = ("vocab_entry", "vocab_kanji_element", "vocab_kana_element", "vocab_sense")
        tables = (*parents, *(name for name in self.rows if name not in parents))
        for table in tables:
            rows = self.rows[table]
            if rows:
                placeholders = ", ".join("?" for _ in rows[0])
                insert = "INSERT" if table in parents else "INSERT OR IGNORE"
                self.database.executemany(f"{insert} INTO {table} VALUES ({placeholders})", rows)
                rows.clear()


def build_database(base, names, output):
    base, names, output = (path.resolve() for path in (base, names, output))
    if output in (base, names):
        raise ValueError("The output must be a different file from both inputs.")

    entities = read_entities(names)
    with TemporaryDirectory(dir=output.parent, prefix=".jmnedict-") as scratch:
        temporary_database = Path(scratch) / output.name
        with closing(sqlite3.connect(base.as_uri() + "?mode=ro", uri=True)) as original:
            if original.execute("PRAGMA user_version").fetchone()[0] != BASE_VERSION:
                raise ValueError(f"The base database must be version {BASE_VERSION}.")
            with closing(sqlite3.connect(temporary_database)) as database:
                original.backup(database)
                database.execute("PRAGMA foreign_keys = ON")
                database.execute("PRAGMA journal_mode = OFF")
                database.execute("""
                    CREATE TABLE jmnedict_entry (
                        entry_id INTEGER PRIMARY KEY REFERENCES vocab_entry(id) ON DELETE CASCADE
                    )
                """)
                importer = NameImporter(database, entities)
                with open_xml(names) as source:
                    events = ElementTree.iterparse(source, events=("start", "end"))
                    _, root = next(events)
                    for event, element in events:
                        if event == "end" and element.tag == "entry":
                            importer.add_entry(element)
                            root.remove(element)
                if not importer.source_ids:
                    raise ValueError("JMnedict contains no entries.")
                importer.write_rows()
                database.commit()
                for table in ("vocab_kanji_element", "vocab_kana_element", "vocab_sense"):
                    database.execute(f"CREATE INDEX IF NOT EXISTS {table}_entry_id ON {table}(entry_id)")
                database.execute(f"PRAGMA user_version = {DATABASE_VERSION}")
                database.commit()
                database.execute("VACUUM")
                if database.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("SQLite reported a problem with the generated database.")
                if database.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("The generated database contains an invalid reference.")
                total = database.execute("SELECT count(*) FROM vocab_entry").fetchone()[0]
                if total != len(importer.existing_ids) + importer.added:
                    raise ValueError("The generated database has an unexpected vocabulary count.")
                name_count = database.execute("SELECT count(*) FROM jmnedict_entry").fetchone()[0]
                if name_count != importer.added:
                    raise ValueError("The generated database has an unexpected JMnedict count.")
        temporary_database.replace(output)

    print(f"Saved {output.name} with {total:,} entries.")
    print(f"Added {importer.added:,} JMnedict entries and kept {importer.retained:,} already in the base.")


def main():
    parser = argparse.ArgumentParser(description="Add JMnedict to the Kanji Dojo dictionary.")
    parser.add_argument("--base", type=Path, default=INPUT_DIR / f"kanji-dojo-data-base-v{BASE_VERSION}.sql")
    parser.add_argument("--names", type=Path, default=INPUT_DIR / "JMnedict-2026-12-03.xml.gz")
    parser.add_argument("--output", type=Path, default=PROJECT_DIR / f"kanji-dojo-data-base-v{DATABASE_VERSION}.sql")
    arguments = parser.parse_args()
    build_database(arguments.base, arguments.names, arguments.output)


if __name__ == "__main__":
    main()
