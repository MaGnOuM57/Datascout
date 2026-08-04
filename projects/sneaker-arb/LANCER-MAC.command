#!/bin/bash
cd "$(dirname "$0")"
echo
echo "  Demarrage... laisse cette fenetre ouverte 2 a 4 minutes."
echo

if command -v python3 >/dev/null 2>&1; then
    python3 bootstrap.py
else
    echo "  PYTHON N'EST PAS INSTALLE."
    echo
    echo "  Va sur https://www.python.org/downloads/ , installe-le,"
    echo "  puis relance ce fichier."
fi

echo
echo "  Termine. Le fichier RAPPORT.TXT est dans ce dossier."
echo
read -n 1 -s -r -p "  Appuie sur une touche pour fermer."
echo
