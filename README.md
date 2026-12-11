# Manufacturing AI Excel Translator Offline

Aplikacja lokalna do tłumaczenia angielskich ciągów Excel na języki używane w zakładach produkcyjnych. Rozpoznaje układ każdego arkusza, uwzględnia terminologię MES i SAP oraz przygotowuje osobną kopię skoroszytu.

Całe tłumaczenie odbywa się na komputerze. Program obsługuje przetwarzanie na CPU Intel lub AMD oraz przyspieszenie Vulkan na zgodnej karcie graficznej. W planowanym zestawie z Intel Core Ultra 7, 32 GB RAM i kartą z 6 GB VRAM działa tryb automatycznego wyboru sprzętu.

## Pierwsze uruchomienie z GitHuba

1. Sklonuj repozytorium lub pobierz kod przez **Code → Download ZIP** i rozpakuj go.
2. Na 64-bitowym Windows z 64-bitowym Pythonem 3.10 lub nowszym uruchom poniższe polecenie w katalogu projektu. Skrypt pobiera przypięte wersje Pythona, bibliotek i model o rozmiarze około 2,5 GB. Każdy pobierany artefakt jest sprawdzany sumą SHA-256. Po przygotowaniu można przenieść gotowy folder projektu na komputer odłączony od sieci.

   ```powershell
   py -3 .\tools\prepare_windows.py
   ```

3. Uruchom `start.bat`. Aplikacja otworzy się pod adresem [127.0.0.1:8501](http://127.0.0.1:8501).

Jeśli masz już gotowy pakiet offline, możesz skopiować z niego katalogi `runtime` i `models` do klonu repozytorium. Do próby z samym glosariuszem wystarczy przygotować środowisko poleceniem `py -3 .\tools\prepare_windows.py --without-model` i wczytać `examples/Proba_offline.xlsx`.

## Uruchomienie na Windows

1. Rozpakuj cały ZIP na lokalnym dysku, najlepiej w krótkiej ścieżce (np. `C:\Translator`). Aplikacja jest przygotowana dla 64-bitowego Windows na procesorach Intel i AMD. Na rozpakowanie i jednoczesne przechowanie ZIP-u zaplanuj około 6 GB wolnego miejsca.
2. Uruchom dwukrotnie `start.bat`. Pakiet zawiera Pythona, zależności i model GGUF. Po rozpakowaniu można uruchomić aplikację przy rozłączonej sieci. Przeglądarka korzysta z lokalnego adresu [127.0.0.1:8501](http://127.0.0.1:8501).
3. Przetłumacz `examples/Proba_offline.xlsx` w trybie **Uzupełnij braki**, żeby sprawdzić wbudowany glosariusz. Plik `examples/Proba_modelu.xlsx` zawiera teksty, na których uruchomi się model lokalny.

Jeśli przeglądarka nie otworzy się automatycznie, użyj adresu podanego przez Streamlit w oknie konsoli. Aby zamknąć aplikację, naciśnij **Ctrl+C** w tym oknie.

## Pierwsze tłumaczenie

1. W zakładce **Skoroszyt** wczytaj plik `.xlsx` lub `.xlsm` i kliknij **Analizuj plik**.
2. Sprawdź wykryte arkusze, wiersze nagłówków i kolumny. Kod języka może mieć postać `.en-US`, `de-CH` lub `pl`. Rozpoznawane są także nazwy, np. `English`, `German` i `Polish`. Przy niejednoznacznym układzie ustaw nagłówek i kolumny ręcznie. Skan automatyczny obejmuje pierwszych 60 wierszy. Ręcznie można wskazać nagłówki dalej w pliku i dodać kolumny bez etykiet.
3. Jeśli tłumaczenie zależy od kontekstu, wskaż kolumny z komentarzem, ekranem lub modułem. Każda wybrana komórka dostarczy do 360 znaków. Wybierz tryb i potwierdź przypisania.
4. Kliknij **Przygotuj plan**. Sprawdź liczbę pozycji dla modelu i kliknij **Rozpocznij tłumaczenie**. Pozycje pokryte przez glosariusz i pamięć są dostępne od razu. Przy pierwszej partii z nowym tekstem model ładuje się z dysku.
5. Zatwierdź, popraw lub odrzuć oczekujące pozycje w **Weryfikacji**. Jedna decyzja może obejmować kilka komórek o tym samym źródle, języku i kontekście. Opcjonalnie zapisz zatwierdzony tekst w pamięci.
6. W zakładce **Skoroszyt** sprawdź raport i podgląd. Kliknij **Przygotuj kopię Excel**, a następnie **Pobierz kopię Excel**. Możesz również pobrać raport jakości w formacie JSON.

| Tryb | Działanie |
|---|---|
| Uzupełnij braki | Zapisuje tłumaczenia w pustych komórkach. |
| Przetłumacz od nowa | Po potwierdzeniu zgody tworzy nowe tłumaczenia dla wszystkich wybranych pozycji z uwzględnieniem glosariusza. |
| Sprawdź istniejące tłumaczenia | Proponuje uzupełnienia i poprawki. Zapis zależy od zatwierdzenia pozycji. |
| Tłumaczenie inteligentne | Uzupełnia braki i kieruje potencjalne problemy w istniejących tłumaczeniach do weryfikacji. |

Propozycje o niepewnym znaczeniu, podejrzanym piśmie lub niezgodnych znacznikach wymagają decyzji użytkownika. Jeśli pobierzesz kopię wcześniej, pozycje oczekujące zachowają dotychczasową treść.

## Pamięć, glosariusz i jakość

Glosariusz umożliwia dodanie preferowanych odpowiedników całych ciągów i terminów występujących w zdaniach. Zatwierdzony odpowiednik regionalny ma pierwszeństwo, a termin ogólny dla danego języka służy jako rezerwa. Pamięć dopasowuje zatwierdzony tekst i wariant językowy. Może użyć dokładnego kontekstu lub wpisu z pustym kontekstem. Obie zakładki pozwalają filtrować, edytować i zatwierdzać wpisy, usuwać je oraz importować i eksportować w formacie JSON.

Import przyjmuje obiekt z polami `version` równym 1, `kind` równym `memory` lub `glossary` oraz tablicą `terms`. Element tablicy zawiera `source`, `language`, `target`, opcjonalny `context` i opcjonalne `approved`. Brak oznaczenia zatwierdzenia oznacza szkic. Wygodnym punktem wyjścia jest przycisk **Eksportuj terminologię**. Daty w tabelach zapisują się w UTC.

Raport sprawdza braki, zgodność znaczników, tekst identyczny ze źródłem, pismo oraz niespójne lub powielone odpowiedniki. W trybach weryfikacji i inteligentnym model ocenia język, regionalizm i sens istniejących tłumaczeń. Pozycje w podobnych językach używających tego samego pisma i odmiany fleksyjne mogą wymagać oceny człowieka. Lokalny model ma różną jakość w zależności od języka, szczególnie przy rzadziej spotykanych wariantach.

## Szybkość, zasoby i wznawianie

Dołączony **Qwen3-4B-Instruct-2507 Q4_K_M** zajmuje około 2,5 GB na dysku. Tryb CPU używa kontekstu do 8192 tokenów. Tryb GPU używa 4096 tokenów, aby ograniczyć wykorzystanie VRAM. Domyślna partia obejmuje maksymalnie 24 pozycje, a liczba wątków zależy od liczby rdzeni fizycznych. W **Ustawieniach** można obniżyć liczbę wątków, aby pozostawić więcej zasobów innym programom. [Karta i licencja modelu](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507)

Na komputerze z Intel Core Ultra 7, 32 GB RAM i kartą z 6 GB VRAM zacznij od ustawienia **Automatycznie**. Program wybierze dedykowaną kartę z obsługą Vulkan, jeśli sterownik zgłasza około 4 GiB wolnej pamięci dla dołączonego modelu. Po rozpoczęciu zadania aplikacja pokazuje użyty tryb. Jeśli karta jest zajęta albo sterownik nie obsługuje Vulkan, aplikacja wykona pracę na CPU. **Tylko CPU** wyłącza użycie GPU, a **Preferuj GPU (Vulkan)** dopuszcza także kartę zintegrowaną, jeśli ma dość pamięci.

Identyczne pozycje mają wspólny wynik w danym zadaniu. Tryby uzupełniania i inteligentny ponownie używają poprawnych wyników tego samego modelu dla identycznego tekstu, języka, kontekstu i glosariusza w kolejnych plikach. **Przetłumacz od nowa** pomija pamięć podręczną modelu. Większość czasu zajmuje generowanie dla unikalnych tekstów. Duży plik z wieloma językami może wymagać dłuższej pracy, zależnie od procesora i długości tekstów.

Każda przetworzona partia trafia do SQLite. Po przerwaniu wczytaj i przeanalizuj ten sam plik, otwórz zadanie z **Historii** i kliknij **Wznów tłumaczenie**. Przy awaryjnym zamknięciu wznowienie jest dostępne w ciągu kilku minut. Dopasowanie pliku odbywa się po SHA-256. Kolejne partie użyją bieżących ustawień modelu, a poprzednie wyniki zostaną wykorzystane podczas eksportu.

Zapisane wcześniej terminy, pamięć i historia są dostępne w nowej wersji. Opcjonalny `config.json` utworzony z `config.example` ustala domyślne wartości przy nowej bazie ustawień lokalnych.

## Zachowanie skoroszytu i prywatność

Aplikacja używa openpyxl do odczytu. Przy eksporcie kopiuje pakiet OOXML i zmienia wyłącznie XML arkuszy zawierających zatwierdzone zmiany. Zachowuje pozostałe części pakietu, w tym definicje stylów, wykresy i makra. Wybrane pola są zapisywane jako tekst, co chroni tekst zaczynający się od `=` przed wykonaniem jako formuły. Formuły, wartości nietekstowe, komórki scalone, obszary danych zewnętrznych, hiperłącza i docelowy tekst z formatowaniem wewnątrz komórki są pomijane. Formuły przeliczają się według ustawień Excela.

Obsługiwane są standardowe pliki OOXML `.xlsx` i `.xlsm` do 75 MB po kompresji oraz do 450 MB po rozpakowaniu. Podpisane cyfrowo, zaszyfrowane, starsze binarne `.xls` i Strict OOXML wymagają zapisania edytowalnej kopii w zgodnym formacie. Chronione arkusze są wyłączane z edycji. Aplikacja wyświetla wykryte ograniczenia w czasie analizy lub planowania.

Model działa w procesie aplikacji przez lokalną bibliotekę llama.cpp z wbudowanym wyborem wariantu CPU i dołączonym Vulkan. Tekst, wybrany kontekst i wyniki pozostają na komputerze. Ustawienia Streamlit wyłączają telemetrię i ograniczają dostęp do przeglądarki na tym samym komputerze.

SQLite zapisuje ustawienia, terminologię, tekst partii, pamięć podręczną modelu i wyniki w `%LOCALAPPDATA%\ManufacturingAIExcelTranslator`. **Historia** umożliwia usuwanie zadań, a **Ustawienia** oferują przycisk czyszczenia pamięci podręcznej. Oryginał skoroszytu pozostaje w miejscu, z którego go wczytano.

## Budowa i testy

- `app.py` udostępnia przepływ pracy w Streamlit.
- `translator/workbook.py`, `locales.py` i `text_rules.py` analizują format, przypisują języki i chronią znaczniki.
- `translator/workflow.py` przygotowuje pozycje i raport jakości, `engine.py` obsługuje partie, a `local_model.py` i `accelerator.py` uruchamiają obliczenia lokalne na CPU lub GPU.
- `translator/storage.py` obsługuje lokalne terminy, zadania i zapis partii.
- `tools/prepare_windows.py` przygotowuje środowisko przenośne Windows z wersji zapisanych w skrypcie i w `requirements-win313.lock`.

Testy tworzą skoroszyty w pamięci. Zestaw obejmuje różne nagłówki i języki, zachowanie pakietu Excel, cztery tryby, znaczniki, wznawianie, buforowanie oraz plan dla 15 600 komórek docelowych. Do samodzielnego uruchomienia testów kodu źródłowego można utworzyć osobne środowisko programistyczne na Pythonie 3.13:

```bat
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install --only-binary=:all: --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu -r requirements.txt pytest
.venv\Scripts\python.exe -m pytest -q
```

Testy jednostkowe używają syntetycznych odpowiedzi modelu. Dołączony plik `examples/Proba_modelu.xlsx` sprawdza także wnioskowanie na faktycznym modelu GGUF.
