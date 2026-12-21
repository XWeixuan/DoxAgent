FROM doxagent-v2:source-repair-baseline-12cd95a5
COPY apply.py patches.json /tmp/doxagent-source-repair/
RUN python /tmp/doxagent-source-repair/apply.py && rm /tmp/doxagent-source-repair/apply.py /tmp/doxagent-source-repair/patches.json
LABEL io.doxagent.global-source-repair="20261218"
