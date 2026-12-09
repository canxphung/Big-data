PAPERSIZE=a4
export PAPERSIZE

.PHONY: all clean

all: main.pdf

main.pdf: main.tex preamble.tex chapters/*.tex figures/*
	PAPERSIZE=a4 xelatex -interaction=nonstopmode main.tex
	PAPERSIZE=a4 xelatex -interaction=nonstopmode main.tex

clean:
	rm -f *.aux *.log *.out *.toc *.lof *.lot *.fls *.fdb_latexmk *.xdv main.pdf
