#!/bin/bash
cd "/Users/wylie/Desktop/Anki Pipeline" || exit 1
( sleep 3 && open "http://localhost:8501" ) &
exec .venv/bin/streamlit run app.py --server.port 8501
