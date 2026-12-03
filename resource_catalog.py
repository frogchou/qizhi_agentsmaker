"""Public resource metadata and the portable references accepted by the middle platform."""
from concurrent.futures import ThreadPoolExecutor

from store import ApiError, DIGEST, SELECTIONS


ROUTES = {"skills":"skills", "mcpTools":"mcp-tools", "datasets":"knowledge-bases"}
CATEGORIES = (*ROUTES,"capabilities")
CAPABILITY_CONTRACT = ("agentId","version","effect","inputSchema","resultSchema")
PUBLIC_FIELDS = ("id","resourceId","token","kind","name","label","description","version","digest","effect","state","available")
FORMAT = "platform-resource-refs/v1"


def read_catalog(middle,contract):
    def read(entry):
        field,route = entry
        try:
            result = middle.call("GET","resources/"+route)
            items = result.get("items")
            if not isinstance(items,list) or any(not isinstance(item,dict) or not isinstance(item.get("id"),str) for item in items):
                raise ApiError(502,"中台的资源目录格式无效")
            public = PUBLIC_FIELDS+(("toolId","simulationToolId","inputSchema","outputSchema","resultContract") if field=="mcpTools" else ("fileCount",) if field=="skills" else ())
            entries = {item["id"]:{key:item[key] for key in public if key in item} for item in items}
            connection = result.get("connection")
            if field=="datasets" and isinstance(connection,dict) and connection.get("status")=="unavailable":
                return field,None,False
            return field,entries,True
        except ApiError as exc:
            # Before the reference endpoints existed the contract only listed names and descriptions.
            previous=contract.get("options",{}).get(field)
            if exc.status==404 and isinstance(previous,list):
                entries={}
                for item in previous:
                    if isinstance(item,dict) and isinstance(item.get("id"),str):
                        public={key:item[key] for key in PUBLIC_FIELDS if key in item}
                        public["available"]=field=="datasets"
                        entries[item["id"]]=public
                return field,entries,False
            return field,None,False
    with ThreadPoolExecutor(max_workers=len(ROUTES)) as pool:
        catalog={key:(items,complete) for key,items,complete in pool.map(read,ROUTES.items())}
    rows=contract.get("options",{}).get("capabilities")
    valid=isinstance(rows,list) and all(isinstance(row,dict) and isinstance(row.get("id"),str) for row in rows)
    catalog["capabilities"]=({row["id"]:{**{key:row[key] for key in ("id","label","description",*CAPABILITY_CONTRACT) if key in row},
                                        "available":True} for row in rows} if valid else None,valid)
    return catalog


def summarize(catalog,configured=True):
    missing = [field for field in CATEGORIES if not catalog.get(field,(None,False))[1]]
    state = "available"
    if not configured:
        state = "unconfigured"
    elif all(catalog.get(k,(None,False))[0] is None for k in CATEGORIES):
        state = "unavailable"
    elif missing:
        state = "partial"
    return {"state":state,"unavailableCategories":missing}


def merge_catalog(options,test,production,configured):
    merged = dict(options)
    merged["resourceCatalogStatus"] = {"test":summarize(test),"production":summarize(production,configured)}
    for field in CATEGORIES:
        test_rows,test_complete = test.get(field,(None,False))
        prod_rows,prod_complete = production.get(field,(None,False))
        test_ids,prod_ids = test_rows or {},prod_rows or {}
        items = []
        for token in sorted(test_ids.keys()|prod_ids.keys()):
            trial,formal = test_ids.get(token),prod_ids.get(token)
            can_test = True if trial and trial.get("available") is True else False if test_complete else None
            can_prod = True if formal and formal.get("available") is True else False if prod_complete else None
            primary = formal if can_prod else trial if can_test else formal or trial
            compare=CAPABILITY_CONTRACT if field=="capabilities" else () if field=="datasets" else ("digest",)
            conflict = bool(can_test and can_prod and any(trial.get(key)!=formal.get(key) for key in compare))
            availability = {"test":False if conflict else can_test,"production":can_prod}
            if conflict:
                availability["conflict"] = True
            items.append({**primary,"available":bool(can_test or can_prod),"availability":availability})
        merged[field] = items
    return merged


def apply_selection(proposal,overrides,options):
    selected = dict(proposal)
    for field in SELECTIONS:
        entries = options.get("datasets" if field=="datasetIds" else field,[])
        usable = {entry["id"] for entry in entries if entry.get("available",True)}
        if field in overrides:
            missing = [key for key in overrides[field] if key not in usable]
            if missing:
                raise ApiError(409,f"{field} 手动选择的资源在当前目录不可用："+", ".join(missing))
            selected[field] = list(overrides[field])
        else:
            selected[field] = [key for key in proposal.get(field,[]) if key in usable]
    return selected


def resource_references(config,options):
    refs = {"format":FORMAT}
    for field in ("skills","mcpTools","datasetIds","capabilities"):
        entries = {entry["id"]:entry for entry in options.get("datasets" if field=="datasetIds" else field,[])}
        pins = []
        for token in config.get(field,[]):
            entry = entries.get(token)
            if not entry or not entry.get("available",True):
                raise ApiError(409,f"{field} 资源不在当前可用目录："+token)
            if field in ("skills","mcpTools"):
                name,version,digest = (entry.get(k) for k in ("resourceId","version","digest"))
                if not isinstance(name,str) or not name or not isinstance(version,str) or token!=name+"@"+version or not isinstance(digest,str) or not DIGEST.fullmatch(digest):
                    raise ApiError(409,f"{field} 资源缺少可验证的版本或摘要："+token)
                pins.append({"id":name,"version":version,"digest":digest})
        if field in ("skills","mcpTools"):
            if len(pins)>16:
                raise ApiError(409,f"目标中台每个候选最多允许 16 项 {field} 资源")
            refs[field] = pins
    return refs


def capability_contracts(config,options):
    selected=set(config.get("capabilities",[]))
    return {row["id"]:{key:row[key] for key in CAPABILITY_CONTRACT if key in row}
            for row in options.get("capabilities",[]) if row["id"] in selected}


def fixture_options(refs,options):
    result={}
    for category in ("skills","mcpTools"):
        entries={item["id"]:item for item in options.get(category,[])}
        result[category]=[]
        for pin in refs[category]:
            token=pin["id"]+"@"+pin["version"]
            item=entries.get(token)
            if not item or item.get("digest")!=pin["digest"]:
                raise ApiError(409,f"无法离线复跑，缺少 {category} {token} 对应摘要 {pin['digest']} 的公开目录元数据")
            keys=("id","digest","description")
            if category=="mcpTools":
                if not item.get("toolId") or item.get("effect") not in ("read","simulate","external_write"):
                    raise ApiError(409,f"无法离线复跑，{token} 的公开目录元数据缺少工具名或调用效果")
                keys+=("toolId","simulationToolId","effect","inputSchema","outputSchema","resultContract")
            result[category].append({key:item[key] for key in keys if key in item})
    return result


def preserve_unknown_selections(project,options):
    """A failed directory read does not revoke the operator's last reviewed references."""
    statuses=options["resourceCatalogStatus"]
    previous=project["draft"].get("config") or project["config"]
    for field in SELECTIONS:
        category="datasets" if field=="datasetIds" else field
        unknown=any(status["state"]!="unconfigured" and category in status["unavailableCategories"] for status in statuses.values())
        if unknown:
            known={item["id"] for item in options[category] if item.get("available")}
            chosen=project["resourceOverrides"].get(field,previous.get(field,[]))
            missing=[token for token in chosen if token not in known]
            if missing:
                raise ApiError(503,f"{field} 目录暂未核实，已保留原选择："+", ".join(missing))
