"""A tiny industrial-style estate: Java Struts + JSP backend and a legacy Angular frontend."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

FILES = {
    "backend/WEB-INF/web.xml": """<?xml version="1.0"?>
<web-app>
  <servlet>
    <servlet-name>action</servlet-name>
    <servlet-class>org.apache.struts.action.ActionServlet</servlet-class>
  </servlet>
  <servlet-mapping>
    <servlet-name>action</servlet-name>
    <url-pattern>*.do</url-pattern>
  </servlet-mapping>
  <security-constraint>
    <web-resource-collection><web-resource-name>loans</web-resource-name><url-pattern>/loans.do</url-pattern></web-resource-collection>
    <auth-constraint><role-name>LOAN_OFFICER</role-name></auth-constraint>
  </security-constraint>
</web-app>
""",
    "backend/WEB-INF/struts-config.xml": """<?xml version="1.0"?>
<struts-config>
  <action-mappings>
    <action path="/loans" type="com.acme.loan.ListLoansAction" name="loanForm">
      <forward name="success" path="/loans.jsp"/>
    </action>
    <action path="/loan/save" type="com.acme.loan.SaveLoanAction" name="loanForm"/>
  </action-mappings>
</struts-config>
""",
    "backend/src/com/acme/loan/ListLoansAction.java": """package com.acme.loan;
import org.apache.struts.action.Action;
public class ListLoansAction extends Action {
  public Object execute() {
    if (!request.isUserInRole("LOAN_OFFICER")) throw new RuntimeException("denied");
    return dao.query("SELECT id, amount, status FROM loans");
  }
}
""",
    "backend/src/com/acme/loan/SaveLoanAction.java": """package com.acme.loan;
import org.apache.struts.action.Action;
public class SaveLoanAction extends Action {
  public Object execute() {
    dao.execute("UPDATE loans SET status = ? WHERE id = ?");
    return mapping.findForward("success");
  }
}
""",
    "backend/src/com/acme/loan/Loan.java": """package com.acme.loan;
import javax.persistence.Entity;
import javax.persistence.Table;
@Entity
@Table(name = "loans")
public class Loan {
  private Long id;
  private Integer amount;
  private String status;
}
""",
    "backend/web/loans.jsp": """<%@ page language="java" %>
<html><body><h1>Loans</h1></body></html>
""",
    "frontend/package.json": json.dumps({
        "name": "loan-ui",
        "dependencies": {"angular": "1.8.3", "@angular/core": "12.2.0"},
    }),
    "frontend/angular.json": '{"version": 1, "projects": {"loan-ui": {}}}',
    "frontend/src/app/app.routes.ts": """import { Routes } from '@angular/router';
import { LoansComponent } from './loans.component';
import { AuthGuard } from './auth.guard';
export const routes: Routes = [
  { path: 'loans', component: LoansComponent, canActivate: [AuthGuard] },
];
""",
    "frontend/src/app/loans.component.ts": """import { HttpClient } from '@angular/common/http';
export class LoansComponent {
  constructor(private http: HttpClient) {
    this.http.get('/api/v1/loans');
  }
}
""",
    "frontend/src/app/auth.guard.ts": "export class AuthGuard {}\n",
    "frontend/app.js": """angular.module('loanApp', ['ngRoute'])
  .config(function($routeProvider) {
    $routeProvider.when('/legacy-loans', { templateUrl: 'loans.html', controller: 'LoansCtrl' });
  });
""",
}


def build(root: Path) -> Path:
    for rel, text in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text if isinstance(text, str) else str(text), encoding="utf-8", newline="\n")
    env = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*env, "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run([*env, "add", "-A"], check=True, capture_output=True)
    subprocess.run([*env, "commit", "-m", "legacy estate"], check=True, capture_output=True)
    return root
