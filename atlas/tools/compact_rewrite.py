"""Mechanical canonical-to-compact compute rewriter used by the offline compaction evaluator."""
import ast,copy

TOKEN_LEN = None

def tok(s, token_len=None):
    fn = token_len or TOKEN_LEN
    return fn(s) if fn is not None else max(1, (len(s) + 3) // 4)
def key(n):return ast.dump(n,include_attributes=False)
def isname(n,s):return isinstance(n,ast.Name) and n.id==s
def const(n,v):return isinstance(n,ast.Constant) and n.value==v
ALIAS={'date_iso':'iso','date_diff_days':'days','size_bytes':'sz','removesuffix':'rmsuf','removeprefix':'rmpre','strptime':'strp','re_extract':'rex','parse_date':'pdate','days_between':'days'}

def children_transform(n,fn):
    nn=copy.deepcopy(n)
    for field,val in ast.iter_fields(nn):
        if isinstance(val,ast.AST):setattr(nn,field,fn(val))
        elif isinstance(val,list):setattr(nn,field,[fn(x) if isinstance(x,ast.AST) else x for x in val])
    return nn

def indexed_template(elements):
    if len(elements)<2:return None
    templates=[];basekey=None;base=None;found=False
    def trans_factory(pos):
      def transform(n):
        nonlocal basekey,base,found
        if isinstance(n,ast.Subscript) and isinstance(n.slice,ast.Constant) and n.slice.value==pos:
            bk=key(n.value)
            if basekey is None:basekey=bk;base=copy.deepcopy(n.value)
            if bk==basekey:
                found=True;return ast.Name(id='x',ctx=ast.Load())
        return children_transform(n,transform)
      return transform
    for pos,elt in enumerate(elements):templates.append(key(trans_factory(pos)(elt)))
    if not(found and basekey and len(set(templates))==1):return None
    def transform(n):
        if isinstance(n,ast.Subscript) and isinstance(n.slice,ast.Constant) and n.slice.value==0 and key(n.value)==basekey:
            return ast.Name(id='x',ctx=ast.Load())
        return children_transform(n,transform)
    return base,len(elements),transform(elements[0])

def subfield(n, field):
    return n if isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and n.slice.value == field else None

def call1(n, name):
    return n if isinstance(n, ast.Call) and isname(n.func, name) and len(n.args) == 1 and not n.keywords else None

def dictkeys(n, names):
    return isinstance(n, ast.Dict) and len(n.keys) == len(names) and len(n.values) == len(names) and all(
        isinstance(k, ast.Constant) and k.value == want for k, want in zip(n.keys, names))

def inverse(n):
    if isinstance(n, ast.Call):
        di = call1(n, 'date_iso')
        if di:
            inner = di.args[0]
            if isinstance(inner, ast.Call) and isname(inner.func, 'strptime') and len(inner.args) == 2 and not inner.keywords:
                return ast.Call(func=ast.Name(id='isop', ctx=ast.Load()), args=[inverse(inner.args[0]), inverse(inner.args[1])], keywords=[])
            first = call1(inner, 'first')
            if first and isinstance(first.args[0], ast.Call) and isname(first.args[0].func, 'split') and len(first.args[0].args) == 2 and const(first.args[0].args[1], ' '):
                return ast.Call(func=ast.Name(id='isod', ctx=ast.Load()), args=[inverse(first.args[0].args[0])], keywords=[])
    if dictkeys(n, ['filename', 'bytes']):
        filename = subfield(n.values[0], 'filename')
        bytes_call = n.values[1] if isinstance(n.values[1], ast.Call) and isname(n.values[1].func, 'size_bytes') and len(n.values[1].args) == 1 else None
        size = subfield(bytes_call.args[0], 'size') if bytes_call else None
        if filename is not None and size is not None and key(filename.value) == key(size.value):
            return ast.Call(func=ast.Name(id='fb', ctx=ast.Load()), args=[inverse(filename.value)], keywords=[])
    if dictkeys(n, ['filename', 'date', 'size']):
        filename = subfield(n.values[0], 'filename')
        date_call = call1(n.values[1], 'date_iso')
        date = subfield(date_call.args[0], 'date') if date_call else None
        size_call = n.values[2] if isinstance(n.values[2], ast.Call) and isname(n.values[2].func, 'size_bytes') and len(n.values[2].args) == 1 else None
        size = subfield(size_call.args[0], 'size') if size_call else None
        if filename is not None and date is not None and size is not None and key(filename.value) == key(date.value) == key(size.value):
            return ast.Call(func=ast.Name(id='fds', ctx=ast.Load()), args=[inverse(filename.value)], keywords=[])
    if dictkeys(n, ['label', 'days']):
        return ast.Call(func=ast.Name(id='ld', ctx=ast.Load()), args=[inverse(n.values[0]), inverse(n.values[1])], keywords=[])
    # has(rows, field, target) for len(where(rows, field, '==', target)) > 0
    if isinstance(n,ast.Compare) and len(n.ops)==1 and isinstance(n.ops[0],ast.Gt) and len(n.comparators)==1 and const(n.comparators[0],0):
        ln=n.left
        if isinstance(ln,ast.Call) and isname(ln.func,'len') and len(ln.args)==1 and not ln.keywords:
            w=ln.args[0]
            if isinstance(w,ast.Call) and isname(w.func,'where') and len(w.args)==4 and not w.keywords and const(w.args[2],'=='):
                return ast.Call(func=ast.Name(id='has',ctx=ast.Load()),args=[inverse(w.args[0]),inverse(w.args[1]),inverse(w.args[3])],keywords=[])
    if isinstance(n,ast.Call):
        # row for first(where ==)
        if isname(n.func,'first') and len(n.args)==1 and not n.keywords:
            w=n.args[0]
            if isinstance(w,ast.Call) and isname(w.func,'where') and len(w.args)==4 and not w.keywords and const(w.args[2],'=='):
                return ast.Call(func=ast.Name(id='row',ctx=ast.Load()),args=[inverse(w.args[0]),inverse(w.args[1]),inverse(w.args[3])],keywords=[])
        # rows_by for equality where
        if isname(n.func,'where') and len(n.args)==4 and not n.keywords and const(n.args[2],'=='):
            return ast.Call(func=ast.Name(id='rows_by',ctx=ast.Load()),args=[inverse(n.args[0]),inverse(n.args[1]),inverse(n.args[3])],keywords=[])
    if isinstance(n,ast.List):
        got=indexed_template(n.elts)
        if got:
            base,count,tmpl=got
            return ast.Call(func=ast.Name(id='imap',ctx=ast.Load()),args=[inverse(base),ast.Constant(count),ast.Constant('x'),inverse(tmpl)],keywords=[])
        for split_at in range(2, len(n.elts) - 1):
            left = indexed_template(n.elts[:split_at])
            right = indexed_template(n.elts[split_at:])
            if left and right and key(left[2]) == key(right[2]):
                def imap_node(segment):
                    base,count,tmpl=segment
                    return ast.Call(func=ast.Name(id='imap',ctx=ast.Load()),args=[inverse(base),ast.Constant(count),ast.Constant('x'),inverse(tmpl)],keywords=[])
                return ast.Call(func=ast.Name(id='imapcat',ctx=ast.Load()),args=[imap_node(left),imap_node(right)],keywords=[])
    nn=children_transform(n,inverse)
    if isinstance(nn,ast.Call) and isinstance(nn.func,ast.Name) and nn.func.id in ALIAS:
        nn.func.id=ALIAS[nn.func.id]
    return nn

def poscall(i):return ast.Call(func=ast.Name(id='v',ctx=ast.Load()),args=[ast.Constant(i)],keywords=[])
def replace_all(root,needlekey,repl):
    class R(ast.NodeTransformer):
        def generic_visit(self,node):
            if key(node)==needlekey:return ast.copy_location(copy.deepcopy(repl),node)
            return super().generic_visit(node)
    return R().visit(root)

def positional_reuse(body):
    if not isinstance(body,ast.Dict):return body
    prior=[];vals=[]
    for idx,(k0,v) in enumerate(zip(body.keys,body.values)):
        original_value = copy.deepcopy(v)
        # Largest expressions first; accept only real token improvements.
        for pi,pv in sorted(prior,key=lambda item:tok(ast.unparse(item[1])),reverse=True):
            before=tok(ast.unparse(v))
            nv=replace_all(v,key(pv),poscall(pi))
            if tok(ast.unparse(nv))<before:v=nv
        vals.append(v);prior.append((idx,original_value))
    return ast.Dict(keys=body.keys,values=vals)

def has_positional(n):
    return any(isinstance(x,ast.Call) and isname(x.func,'v') for x in ast.walk(n))
def collect(n,counts,nodes):
    if isinstance(n,(ast.Call,ast.Subscript,ast.BinOp,ast.Compare,ast.IfExp,ast.BoolOp,ast.JoinedStr)):
        if not has_positional(n) and not any(isinstance(x,(ast.Lambda,ast.ListComp,ast.GeneratorExp,ast.SetComp,ast.DictComp)) for x in ast.walk(n)):
            k=key(n);counts[k]=counts.get(k,0)+1;nodes.setdefault(k,n)
    for ch in ast.iter_child_nodes(n):collect(ch,counts,nodes)
def render(body,bindings):
    if bindings:
        d=ast.Dict(keys=[ast.Constant(n) for n,v in bindings],values=[v for n,v in bindings])
        out=ast.Call(func=ast.Name(id='lets',ctx=ast.Load()),args=[d,body],keywords=[])
    else:out=body
    return ast.unparse(ast.fix_missing_locations(copy.deepcopy(out)))
def trial(body,bindings):return tok(render(body,bindings))
NAMES=['_a','_b','_c','_d','_e','_f','_g','_h','_i','_j','_k','_l','_m','_n','_o','_p','_q','_r','_s','_t','aa','ab','ac','ad','ae','af','ag','ah']
def cse(body,input_names=()):
    bindings=[];best_tokens=trial(body,bindings);used=set(input_names);ni=0
    while len(bindings)<30:
        counts={};nodes={};collect(body,counts,nodes)
        for bn,bv in bindings:collect(bv,counts,nodes)
        best=None
        for k,c in counts.items():
            if c<2 or k==key(body):continue
            n=nodes[k];cost=tok(ast.unparse(n))
            if cost<4:continue
            existing=None
            for bn,bv in bindings:
                if key(bv)==k:existing=bn;break
            if existing:name=existing
            else:
                while ni<len(NAMES) and NAMES[ni] in used:ni+=1
                if ni>=len(NAMES):continue
                name=NAMES[ni]
            nb=replace_all(copy.deepcopy(body),k,ast.Name(id=name,ctx=ast.Load()))
            nbind=[]
            for bn,bv in bindings:
                if bn==name and key(bv)==k:nbind.append((bn,copy.deepcopy(bv)))
                else:nbind.append((bn,replace_all(copy.deepcopy(bv),k,ast.Name(id=name,ctx=ast.Load()))))
            if existing is None:nbind.insert(0,(name,copy.deepcopy(n)))
            nt=trial(nb,nbind);imp=best_tokens-nt
            if imp>0 and (best is None or nt<best[0]):best=(nt,nb,nbind,existing,name)
        if best is None:break
        best_tokens,body,bindings,existing,name=best
        if existing is None:used.add(name);ni+=1
    return body,bindings

def compact_expr(expr,input_names=()):
    tree=ast.parse(expr,mode='eval')
    body=inverse(tree.body)
    body=positional_reuse(body)
    body,bindings=cse(body,input_names)
    return render(body,bindings)
