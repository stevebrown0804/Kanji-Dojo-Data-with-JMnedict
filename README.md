# Kanji Dojo Data

Data and scripts used by the [Kanji Dojo](https://github.com/syt0r/Kanji-Dojo) application

Characters and expressions are located in ```data/``` folder

Scripts to manipulate data are in the ```src``` directory, under ```task``` package.
They can be executed using IntelliJ IDEA or by running a command with required task name

Tasks:

* ```./gradlew run -Ptask=ExportCharactersJson```
* ```./gradlew run -Ptask=ExportDatabase```
* ```./gradlew run -Ptask=ExportExpressionsJson```
* ```./gradlew run -Ptask=ValidateJson```
* ```./gradlew run -Ptask=ExportVariantsInfo```
* ```./gradlew run -Ptask=ApplyExpressionRanks```

If you wish to run scripts you'll need to download necessary data. Scripts and links for downloading
can be found in ```parser_data/``` directory

Download tasks:

* ```./gradlew downloadRadkFile```
* ```./gradlew downloadLeedsFrequencies```
* ```./gradlew downloadjmdictFuriganaJson```
* ```./gradlew downloadYomichanJlptVocab```
* TODO - replace all other bash scripts with gradle tasks

## Build the database with JMnedict

The Python 3 importer combines the existing version 15 SQLite database with
JMnedict and additional verified station names. It writes
`kanji-dojo-data-base-v18.sql`. Existing dictionary entries and their IDs
carry forward. The generated SQLite database includes the indexes
Kanji Dojo uses to load each word's details.

The base database and JMnedict download are stored in `parser_data/`.

| Input | Source | SHA-256 |
| --- | --- | --- |
| `kanji-dojo-data-base-v15.sql` | [Kanji Dojo Data v15.0](https://github.com/syt0r/Kanji-Dojo-Data/releases/tag/v15.0) | `95971d78a2d0cd395f29bdaa2bed707dee2e2bea7f66dc4756c121be3bbb2732` |
| `JMnedict-2026-12-03.xml.gz` | [JMnedict from the Electronic Dictionary Research and Development Group](https://www.edrdg.org/enamdict/enamdict_doc.html), December 3, 2026 version | `9badec7f1ef6b96b4ca55d69e92065ed14d22aafcb51b5fd488aa6f09b344ac9` |

The [verified station list](data/verified_stations.tsv) includes each station's
written name, kana reading, operator, location when known, and a link to the
operator's published information. The importer omits names already in the
dictionary, including versions with or without a trailing 駅.
The additions appear under Station names in Kanji Dojo.

The default build can be run from the Data repository with
`python import_jmnedict.py`. The `--base`, `--names`, `--stations` and `--output`
options accept other paths. `--names` accepts compressed or uncompressed
JMnedict XML.

JMnedict is available under the [Electronic Dictionary Research and Development
Group's dictionary license](https://www.edrdg.org/edrdg/newlic.html), including
Creative Commons Attribution-ShareAlike 4.0 terms for the dictionary data.

### Data Sources and Credits

* **KanjiVG**</br>
  Provides writing strokes, radicals information </br>
  License: Creative Commons Attribution-Share Alike 3.0</br>
  Link: https://kanjivg.tagaini.net/
* **Kanji Dic**</br>
  Provides characters info, such as meanings, readings and classifications </br>
  License: Creative Commons Attribution-Share Alike 3.0</br>
  Link: http://www.edrdg.org/wiki/index.php/KANJIDIC_Project
* **JMDict**</br>
  Japanese-Multilingual dictionary, provides expressions </br>
  License: Creative Commons Attribution-Share Alike 4.0</br>
  Link: https://www.edrdg.org/jmdict/j_jmdict.html
* **RADKFILE**
  Provides a decomposition of kanji into radicals to support software which provides a lookup
  service using kanji components
  License: Creative Commons Attribution-Share Alike 4.0
  Link: https://www.edrdg.org/krad/kradinf.html
* **JmdictFurigana**</br>
  Open-source furigana resource to complement the EDICT/Jmdict and ENAMDICT/Jmnedict dictionary
  files </br>
  License: Creative Commons Attribution-Share Alike 4.0</br>
  Link: https://github.com/Doublevil/JmdictFurigana
* **Tanos by Jonathan Waller**</br>
  Provides JLPT classification for kanji </br>
  License: Creative Commons BY</br>
  Link: http://www.tanos.co.uk/jlpt/
* **Frequency list by Leeds university**</br>
  Words ranking by frequency of usage in internet </br>
  License: Creative Commons BY</br>
  Link: http://corpus.leeds.ac.uk/list.html
* **yomichan-jlpt-vocab**</br>
  This meta dictionary adds JLPT-level tags to words in Yomichan. Provides associations between JLPT words from Tanos and JMDict</br>
  License: Creative Commons Attribution-Share Alike 4.0</br>
  Link: https://github.com/stephenmk/yomichan-jlpt-vocab</br>