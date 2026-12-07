"""Inspect an n8n export and compare it with the dashboard integration, offline.

Prints node names/types and table names, never credential values or SQL contents.
"""

import argparse
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
TABLES = (
    'Processamento', 'Processamento_Log_JSON', 'Documento_Projeto', 'Vaga_Processada',
    'Vaga_Competencia', 'Matching_Execucao', 'Matching_Execucao_Vaga', 'Candidato_Ranqueado',
    'Candidato_Score_Detalhado', 'Candidato_Competencia_Match', 'Candidato_Lacuna',
)


def load(path):
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if isinstance(data, list):
        if len(data) != 1:
            raise ValueError('Export one workflow at a time')
        data = data[0]
    if not isinstance(data, dict) or not isinstance(data.get('nodes'), list):
        raise ValueError('Expected an n8n workflow export')
    return data


def inspect(source, baseline):
    nodes = {node['name']: node for node in source['nodes']}
    reference = {node['name']: node for node in baseline['nodes']}
    mysql = [name for name, node in nodes.items() if node['type'] == 'n8n-nodes-base.mySql']
    serialized = json.dumps([node.get('parameters', {}) for node in nodes.values()])
    webhooks = [
        {'node': name, 'method': node['parameters'].get('httpMethod', 'GET'),
         'path': node['parameters'].get('path')}
        for name, node in nodes.items() if node['type'] == 'n8n-nodes-base.webhook'
    ]
    referenced = [table for table in TABLES if re.search(r'\b' + table + r'\b', serialized, re.I)]
    return {
        'name': source.get('name'), 'node_count': len(nodes),
        'mysql_nodes': mysql,
        'persistence_note': 'MySQL nodes found; inspect operations, transactions and mappings.'
                            if mysql else 'No MySQL nodes: persistence is not established by this export.',
        'referenced_tables': referenced,
        'credential_types': sorted({kind for node in nodes.values() for kind in node.get('credentials', {})}),
        'webhooks': webhooks,
        'added_nodes': sorted(nodes.keys() - reference.keys()),
        'missing_baseline_nodes': sorted(reference.keys() - nodes.keys()),
        'changed_nodes': sorted(name for name in nodes.keys() & reference.keys()
                                if any(nodes[name].get(key) != reference[name].get(key)
                                       for key in ('type', 'typeVersion', 'parameters'))),
        'connections_changed': source.get('connections') != baseline.get('connections'),
        'pinned_nodes': sorted(source.get('pinData', {})),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', type=Path)
    parser.add_argument('--baseline', type=Path, default=ROOT / 'Workflow - Textract.json')
    args = parser.parse_args()
    print(json.dumps(inspect(load(args.workflow), load(args.baseline)), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
